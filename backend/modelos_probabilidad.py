from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from math import exp, factorial, lgamma, log
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo


FUERZA_PRIOR_LIGA = 30.0
MIN_MUESTRA_NEGATIVE_BINOMIAL = 30
VIDA_MEDIA_DIAS = 730.0
MODELO_VERSION = "edge-latam-2026-12-08-v1"


def _fecha(partido: Dict[str, object]) -> Optional[date]:
    texto = str(partido.get("fecha_local") or partido.get("fecha") or "")
    try:
        fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        if fecha.tzinfo is not None:
            fecha = fecha.astimezone(ZoneInfo("America/Bogota"))
        return fecha.date()
    except ValueError:
        return None


def _total_real_oficial(pick: Dict[str, object]) -> Optional[float]:
    if pick.get("resultado_estimado") is not False:
        return None
    if pick.get("resultado_pick") not in {"GANADO", "PERDIDO"}:
        return None
    if pick.get("resultado_fuente") not in {"API-Football", "API Football"}:
        return None
    try:
        return float(pick["total_real"])
    except (KeyError, TypeError, ValueError):
        return None


def observaciones_cuenta(
    historial: object,
    tipo: str,
    fecha_referencia: Optional[date] = None,
    liga: Optional[str] = None,
    league_id: object = None,
    pais: Optional[str] = None,
) -> List[Tuple[float, float]]:
    """Official prior match totals only; estimated settlements never train models."""
    if not isinstance(historial, list):
        return []
    muestra: List[Tuple[float, float]] = []
    for partido in historial:
        if not isinstance(partido, dict) or not partido.get("es_finalizado"):
            continue
        fecha = _fecha(partido)
        if fecha_referencia and (fecha is None or fecha >= fecha_referencia):
            continue
        if not _misma_liga(partido, liga, league_id, pais):
            continue
        picks = partido.get("picks_valor", [])
        if not isinstance(picks, list):
            continue
        for pick in picks:
            if not isinstance(pick, dict) or pick.get("tipo") != tipo:
                continue
            total = _total_real_oficial(pick)
            if total is None or total < 0:
                continue
            peso = 1.0
            if fecha_referencia and fecha:
                edad = max(0, (fecha_referencia - fecha).days)
                peso = 0.5 ** (edad / VIDA_MEDIA_DIAS)
            muestra.append((total, peso))
    return muestra


def media_jerarquica(
    media_liga: float,
    historial: object,
    tipo: str,
    fecha_referencia: Optional[date] = None,
    liga: Optional[str] = None,
    league_id: object = None,
    pais: Optional[str] = None,
) -> Tuple[float, int]:
    """Shrink the observed competition mean toward its league prior."""
    observaciones = observaciones_cuenta(historial, tipo, fecha_referencia, liga, league_id, pais)
    suma_pesos = sum(peso for _, peso in observaciones)
    suma_totales = sum(total * peso for total, peso in observaciones)
    estimacion = (suma_totales + FUERZA_PRIOR_LIGA * media_liga) / (suma_pesos + FUERZA_PRIOR_LIGA)
    return estimacion, len(observaciones)


def _nombre_clave(texto: object) -> str:
    normalizado = unicodedata.normalize("NFKD", str(texto or "").casefold())
    return " ".join("".join(c for c in normalizado if not unicodedata.combining(c)).split())


def _misma_liga(
    partido: Dict[str, object], liga: Optional[str], league_id: object = None, pais: Optional[str] = None
) -> bool:
    id_objetivo = str(league_id or "").strip()
    id_historico = str(partido.get("league_id") or "").strip()
    if id_objetivo and id_historico:
        return id_objetivo == id_historico
    pais_objetivo = _nombre_clave(pais)
    pais_historico = _nombre_clave(partido.get("pais"))
    liga_objetivo = _nombre_clave(liga)
    liga_historica = _nombre_clave(partido.get("liga"))
    # If either official ID is missing, require both country and competition.
    return bool(
        pais_objetivo
        and pais_historico
        and pais_objetivo == pais_historico
        and liga_objetivo
        and liga_historica == liga_objetivo
    )


def _coincide_equipo(partido: Dict[str, object], team_id: object, nombre: object, lado: str) -> bool:
    id_objetivo = str(team_id or "").strip()
    id_historico = str(partido.get(lado + "_id") or "").strip()
    if id_objetivo and id_historico:
        return id_objetivo == id_historico
    nombre_objetivo = _nombre_clave(nombre)
    nombre_historico = _nombre_clave(partido.get(lado))
    return bool(nombre_objetivo and nombre_historico and nombre_objetivo == nombre_historico)


def observaciones_cuenta_equipo(
    historial: object,
    tipo: str,
    team_id: object,
    nombre: object,
    fecha_referencia: Optional[date] = None,
    liga: Optional[str] = None,
    league_id: object = None,
    pais: Optional[str] = None,
) -> List[Tuple[float, float]]:
    """Official final totals for games involving one club, before the target date."""
    if not isinstance(historial, list):
        return []
    muestra: List[Tuple[float, float]] = []
    for partido in historial:
        if not isinstance(partido, dict) or not partido.get("es_finalizado"):
            continue
        fecha = _fecha(partido)
        if fecha_referencia and (fecha is None or fecha >= fecha_referencia):
            continue
        if not _misma_liga(partido, liga, league_id, pais):
            continue
        coincide_id = (
            _coincide_equipo(partido, team_id, nombre, "local")
            or _coincide_equipo(partido, team_id, nombre, "visitante")
        )
        if not coincide_id:
            continue
        picks = partido.get("picks_valor", [])
        total = None
        if isinstance(picks, list):
            for pick in picks:
                if isinstance(pick, dict) and pick.get("tipo") == tipo:
                    total = _total_real_oficial(pick)
                    if total is not None:
                        break
        if total is None:
            resultado = partido.get("resultado_real")
            claves = {
                "corners_over_8_5": "corners_total",
                "tarjetas_over_4_5": "tarjetas_total",
                "tiros_over_8_5": "tiros_a_puerta_total",
            }
            if isinstance(resultado, dict) and resultado.get("fuente") == "API-Football":
                try:
                    total = float(resultado.get(claves.get(tipo, "")))
                except (TypeError, ValueError):
                    total = None
        if total is None or total < 0:
            continue
        peso = 1.0
        if fecha_referencia and fecha:
            edad = max(0, (fecha_referencia - fecha).days)
            peso = 0.5 ** (edad / VIDA_MEDIA_DIAS)
        muestra.append((total, peso))
    return muestra


def media_cuenta_jerarquica_equipos(
    media_liga: float,
    historial: object,
    tipo: str,
    local_id: object,
    local: object,
    visitante_id: object,
    visitante: object,
    fecha_referencia: Optional[date] = None,
    liga: Optional[str] = None,
    league_id: object = None,
    pais: Optional[str] = None,
) -> Tuple[float, int, str]:
    """Pool each club's official count mean toward the league, then combine the clubs."""
    perfiles = [
        observaciones_cuenta_equipo(historial, tipo, local_id, local, fecha_referencia, liga, league_id, pais),
        observaciones_cuenta_equipo(historial, tipo, visitante_id, visitante, fecha_referencia, liga, league_id, pais),
    ]
    estimaciones = []
    for muestra in perfiles:
        suma_pesos = sum(peso for _, peso in muestra)
        suma_totales = sum(total * peso for total, peso in muestra)
        estimacion = (suma_totales + FUERZA_PRIOR_LIGA * media_liga) / (suma_pesos + FUERZA_PRIOR_LIGA)
        estimaciones.append(estimacion)
    n = sum(len(muestra) for muestra in perfiles)
    if not n:
        return float(media_liga), 0, "prior de liga (sin liquidaciones oficiales por equipo)"
    if not perfiles[0] or not perfiles[1]:
        equipo = estimaciones[1] if not perfiles[0] else estimaciones[0]
        return 0.70 * equipo + 0.30 * media_liga, n, "histórico de un equipo + promedio de liga"
    return sum(estimaciones) / 2.0, n, "históricos de ambos equipos contraídos al promedio de liga"


def _marcador_oficial(partido: Dict[str, object]) -> Optional[Tuple[int, int]]:
    resultado = partido.get("resultado_real")
    fuentes_oficiales = {"API-Football", "API Football"}
    if isinstance(resultado, dict) and resultado.get("fuente") in fuentes_oficiales:
        local, visitante = resultado.get("marcador_local"), resultado.get("marcador_visitante")
        try:
            return int(local), int(visitante)
        except (TypeError, ValueError):
            marcador_estructurado = resultado.get("marcador_final")
            coincidencia = re.match(r"^\s*(\d+)\s*[-:]\s*(\d+)\s*$", str(marcador_estructurado or ""))
            if coincidencia:
                return int(coincidencia.group(1)), int(coincidencia.group(2))
    if partido.get("resultado_fuente") not in fuentes_oficiales:
        return None
    marcador = str(partido.get("marcador_final") or "")
    coincidencia = re.match(r"^\s*(\d+)\s*[-:]\s*(\d+)\s*$", marcador)
    return (int(coincidencia.group(1)), int(coincidencia.group(2))) if coincidencia else None


def _marcadores_previos(
    historial: object, fecha_referencia: Optional[date], liga: Optional[str], league_id: object = None,
    pais: Optional[str] = None,
) -> List[Tuple[int, int]]:
    if not isinstance(historial, list):
        return []
    marcadores = []
    for partido in historial:
        if not isinstance(partido, dict) or not partido.get("es_finalizado"):
            continue
        fecha = _fecha(partido)
        if fecha_referencia and (fecha is None or fecha >= fecha_referencia):
            continue
        if not _misma_liga(partido, liga, league_id, pais):
            continue
        marcador = _marcador_oficial(partido)
        if marcador is not None:
            marcadores.append(marcador)
    return marcadores


def _poisson_pmf(media: float, goles: int) -> float:
    return exp(-media) * (media ** goles) / factorial(goles) if media else (1.0 if goles == 0 else 0.0)


def estimar_rho_dixon_coles(
    marcadores: List[Tuple[int, int]], media_local_liga: float, media_visitante_liga: float
) -> Optional[float]:
    """Fit a conservative league low-score dependence only with 100+ official scores."""
    return _estimar_rho_dixon_coles_cached(tuple(marcadores), media_local_liga, media_visitante_liga)


@lru_cache(maxsize=128)
def _estimar_rho_dixon_coles_cached(
    marcadores: Tuple[Tuple[int, int], ...], media_local_liga: float, media_visitante_liga: float
) -> Optional[float]:
    if len(marcadores) < 100 or media_local_liga <= 0 or media_visitante_liga <= 0:
        return None
    mejor_rho, mejor_logverosimilitud = 0.0, float("-inf")
    for paso in range(-150, 151):
        rho = paso / 1000.0
        logverosimilitud = 0.0
        valido = True
        for local, visitante in marcadores:
            factor = 1.0
            if (local, visitante) == (0, 0):
                factor = 1.0 - media_local_liga * media_visitante_liga * rho
            elif (local, visitante) == (0, 1):
                factor = 1.0 + media_local_liga * rho
            elif (local, visitante) == (1, 0):
                factor = 1.0 + media_visitante_liga * rho
            elif (local, visitante) == (1, 1):
                factor = 1.0 - rho
            if factor <= 0:
                valido = False
                break
            logverosimilitud += log(max(1e-300, _poisson_pmf(media_local_liga, local)))
            logverosimilitud += log(max(1e-300, _poisson_pmf(media_visitante_liga, visitante)))
            logverosimilitud += log(factor)
        if valido and logverosimilitud > mejor_logverosimilitud:
            mejor_rho, mejor_logverosimilitud = rho, logverosimilitud
    return mejor_rho


def parametro_dependencia_goles(
    historial: object,
    fecha_referencia: Optional[date],
    liga: Optional[str],
    media_local_liga: float,
    media_visitante_liga: float,
    league_id: object = None,
    pais: Optional[str] = None,
) -> Tuple[Optional[float], int]:
    marcadores = _marcadores_previos(historial, fecha_referencia, liga, league_id, pais)
    return estimar_rho_dixon_coles(marcadores, media_local_liga, media_visitante_liga), len(marcadores)


def probabilidad_1x_dixon_coles(media_local: float, media_visitante: float, rho: Optional[float]) -> float:
    """Joint scoreline probability for 1X with a fitted low-score dependence term."""
    ajuste = rho or 0.0
    maximo = max(20, int(max(media_local, media_visitante) * 6 + 10))
    p_local = [_poisson_pmf(media_local, g) for g in range(maximo + 1)]
    p_visitante = [_poisson_pmf(media_visitante, g) for g in range(maximo + 1)]
    probabilidad = 0.0
    for gl, p_gl in enumerate(p_local):
        for gv, p_gv in enumerate(p_visitante):
            factor = 1.0
            if (gl, gv) == (0, 0):
                factor = 1.0 - media_local * media_visitante * ajuste
            elif (gl, gv) == (0, 1):
                factor = 1.0 + media_local * ajuste
            elif (gl, gv) == (1, 0):
                factor = 1.0 + media_visitante * ajuste
            elif (gl, gv) == (1, 1):
                factor = 1.0 - ajuste
            if gl >= gv:
                probabilidad += p_gl * p_gv * max(0.0, factor)
    return min(1.0, max(0.0, probabilidad))


def _muestra_goles_equipo(
    historial: object,
    team_id: object,
    nombre: object,
    lado: str,
    fecha_referencia: Optional[date],
    liga: Optional[str],
    league_id: object = None,
    pais: Optional[str] = None,
) -> Tuple[List[float], List[float]]:
    anotados: List[float] = []
    recibidos: List[float] = []
    if not isinstance(historial, list):
        return anotados, recibidos
    id_buscado = str(team_id or "")
    nombre_buscado = _nombre_clave(nombre)
    for partido in historial:
        if not isinstance(partido, dict) or not partido.get("es_finalizado"):
            continue
        fecha = _fecha(partido)
        if fecha_referencia and (fecha is None or fecha >= fecha_referencia):
            continue
        if not _misma_liga(partido, liga, league_id, pais):
            continue
        marcador = _marcador_oficial(partido)
        if marcador is None:
            continue
        local_id = str(partido.get("local_id") or "")
        visitante_id = str(partido.get("visitante_id") or "")
        local_nombre = _nombre_clave(partido.get("local"))
        visitante_nombre = _nombre_clave(partido.get("visitante"))
        coincide_local = _coincide_equipo(partido, team_id, nombre, "local")
        coincide_visitante = _coincide_equipo(partido, team_id, nombre, "visitante")
        if lado == "local" and coincide_local:
            anotados.append(float(marcador[0]))
            recibidos.append(float(marcador[1]))
        elif lado == "visitante" and coincide_visitante:
            anotados.append(float(marcador[1]))
            recibidos.append(float(marcador[0]))
    return anotados, recibidos


def _contraccion_media(muestra: List[float], prior: float) -> float:
    return (sum(muestra) + FUERZA_PRIOR_LIGA * prior) / (len(muestra) + FUERZA_PRIOR_LIGA)


def fuerzas_goles(
    partido: Dict[str, object],
    perfil_local: Dict[str, object],
    perfil_visitante: Dict[str, object],
    promedio_liga_local: float,
    promedio_liga_visitante: float,
    historial: object,
    fecha_referencia: Optional[date],
) -> Tuple[float, float, str, int]:
    """Estimate expected goals from home/away attack and defensive rates with league priors."""
    anotados_local, defensa_local_muestra = _muestra_goles_equipo(
        historial, partido.get("local_id"), partido.get("local"), "local", fecha_referencia, partido.get("liga"), partido.get("league_id"), partido.get("pais"),
    )
    anotados_visitante, defensa_visitante_muestra = _muestra_goles_equipo(
        historial, partido.get("visitante_id"), partido.get("visitante"), "visitante", fecha_referencia, partido.get("liga"), partido.get("league_id"), partido.get("pais"),
    )
    n_local = max(0, int(float(perfil_local.get("total_partidos_10anos", 0) or 0) / 2))
    n_visitante = max(0, int(float(perfil_visitante.get("total_partidos_10anos", 0) or 0) / 2))
    ataque_local_bruto = perfil_local.get("prom_goles_casa_10anos")
    ataque_visitante_bruto = perfil_visitante.get("prom_goles_fuera_10anos")
    if ataque_local_bruto is None and anotados_local:
        ataque_local_bruto, n_local = sum(anotados_local) / len(anotados_local), len(anotados_local)
    if ataque_visitante_bruto is None and anotados_visitante:
        ataque_visitante_bruto, n_visitante = sum(anotados_visitante) / len(anotados_visitante), len(anotados_visitante)
    try:
        ataque_local = float(ataque_local_bruto) if ataque_local_bruto is not None else promedio_liga_local
    except (TypeError, ValueError):
        ataque_local = promedio_liga_local
    try:
        ataque_visitante = float(ataque_visitante_bruto) if ataque_visitante_bruto is not None else promedio_liga_visitante
    except (TypeError, ValueError):
        ataque_visitante = promedio_liga_visitante
    ataque_local = (n_local * ataque_local + FUERZA_PRIOR_LIGA * promedio_liga_local) / (n_local + FUERZA_PRIOR_LIGA)
    ataque_visitante = (n_visitante * ataque_visitante + FUERZA_PRIOR_LIGA * promedio_liga_visitante) / (n_visitante + FUERZA_PRIOR_LIGA)

    defensa_local = _contraccion_media(defensa_local_muestra, promedio_liga_visitante)
    defensa_visitante = _contraccion_media(defensa_visitante_muestra, promedio_liga_local)
    lambda_local = ataque_local * defensa_visitante / max(0.1, promedio_liga_local)
    lambda_visitante = ataque_visitante * defensa_local / max(0.1, promedio_liga_visitante)
    n_defensa = len(defensa_local_muestra) + len(defensa_visitante_muestra)
    etiqueta = "ataque local {:.2f}, defensa visitante {:.2f}; ataque visitante {:.2f}, defensa local {:.2f}".format(
        ataque_local, defensa_visitante, ataque_visitante, defensa_local,
    )
    return max(0.01, lambda_local), max(0.01, lambda_visitante), etiqueta, n_defensa


def _dispersion_nb(observaciones: List[Tuple[float, float]]) -> Optional[float]:
    if not observaciones:
        return None
    suma_pesos = sum(peso for _, peso in observaciones)
    suma_pesos2 = sum(peso * peso for _, peso in observaciones)
    n_efectivo = suma_pesos * suma_pesos / suma_pesos2 if suma_pesos2 else 0.0
    if n_efectivo < MIN_MUESTRA_NEGATIVE_BINOMIAL:
        return None
    media = sum(valor * peso for valor, peso in observaciones) / suma_pesos
    varianza = sum(peso * (valor - media) ** 2 for valor, peso in observaciones) / suma_pesos
    if media <= 0 or varianza <= media * 1.02:
        return None
    # NB(size=k) has variance = mean + mean²/k. Bound extreme fits from thin tails.
    return max(0.5, min(100.0, media * media / (varianza - media)))


def probabilidad_poisson_over(media: float, linea: float) -> float:
    if media < 0:
        raise ValueError("La media no puede ser negativa")
    limite = int(linea)
    acumulada = sum(exp(-media + n * log(media) - lgamma(n + 1)) if media else (1.0 if n == 0 else 0.0)
                    for n in range(limite + 1))
    return min(1.0, max(0.0, 1.0 - acumulada))


def probabilidad_binomial_negativa_over(media: float, linea: float, size: float) -> float:
    """P(X > line) for a negative-binomial count distribution parameterized by mean and size."""
    if media < 0 or size <= 0:
        raise ValueError("La media debe ser no negativa y size debe ser positivo")
    limite = int(linea)
    p = size / (size + media) if media else 1.0
    acumulada = 0.0
    for n in range(limite + 1):
        log_pmf = lgamma(n + size) - lgamma(size) - lgamma(n + 1)
        if media:
            log_pmf += size * log(p) + n * log(1.0 - p)
        elif n:
            continue
        acumulada += exp(log_pmf)
    return min(1.0, max(0.0, 1.0 - acumulada))


def probabilidad_over_conteo(
    media: float,
    linea: float,
    historial: object,
    tipo: str,
    fecha_referencia: Optional[date] = None,
    liga: Optional[str] = None,
    league_id: object = None,
    pais: Optional[str] = None,
) -> Tuple[float, str, int]:
    """Use NB only after enough verified outcomes show over-dispersion; otherwise Poisson."""
    observaciones = observaciones_cuenta(historial, tipo, fecha_referencia, liga, league_id, pais)
    size = _dispersion_nb(observaciones)
    if size is not None:
        return probabilidad_binomial_negativa_over(media, linea, size), "Binomial negativa (dispersión aprendida)", len(observaciones)
    return probabilidad_poisson_over(media, linea), "Poisson (referencia mientras se acumulan datos oficiales)", len(observaciones)


def frecuencia_bayesiana(
    perfiles: List[Tuple[float, int]],
    prior_liga: float,
    fuerza_prior: float = FUERZA_PRIOR_LIGA,
) -> float:
    """Combine team rates and the competition rate with a Beta-binomial style prior."""
    numerador = fuerza_prior * prior_liga
    denominador = fuerza_prior
    for porcentaje, partidos in perfiles:
        n = max(0, int(partidos))
        p = min(1.0, max(0.0, float(porcentaje)))
        numerador += n * p
        denominador += n
    return min(1.0, max(0.0, numerador / denominador if denominador else prior_liga))


def probabilidad_implicita_sin_margen(cuota_over: float, cuota_under: float) -> float:
    """Remove the two-way market overround from a matched over/under pair."""
    if cuota_over <= 1 or cuota_under <= 1:
        raise ValueError("Las cuotas decimales deben ser mayores que 1")
    p_over = 1.0 / cuota_over
    p_under = 1.0 / cuota_under
    return p_over / (p_over + p_under)
