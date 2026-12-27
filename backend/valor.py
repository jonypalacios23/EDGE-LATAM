from __future__ import annotations

from datetime import date, datetime, timezone
from math import exp, factorial
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

if __package__:
    from .calibracion import INTEGRIDAD_VERSION, calibrar_probabilidad_detallada
    from .modelos_probabilidad import (
        MODELO_VERSION, fuerzas_goles, media_cuenta_jerarquica_equipos, parametro_dependencia_goles,
        probabilidad_1x_dixon_coles, probabilidad_implicita_sin_margen,
        probabilidad_over_conteo, probabilidad_poisson_over,
    )
else:
    from calibracion import INTEGRIDAD_VERSION, calibrar_probabilidad_detallada
    from modelos_probabilidad import (
        MODELO_VERSION, fuerzas_goles, media_cuenta_jerarquica_equipos, parametro_dependencia_goles,
        probabilidad_1x_dixon_coles, probabilidad_implicita_sin_margen,
        probabilidad_over_conteo, probabilidad_poisson_over,
    )


EDGE_MINIMO = 0.08
STAKE_MINIMO = 0.01
STAKE_MAXIMO = 0.04
FRACCION_KELLY = 0.25

# Referencias orientativas cuando el archivo no trae una cuota observada.
CUOTAS_REFERENCIA = {
    "corners_over_8_5": 1.83,
    "goles_over_2_5": 2.10,
    "tarjetas_over_4_5": 1.90,
    "tiros_over_8_5": 1.85,
    "doble_oportunidad_1x": 1.30,
}

MERCADOS = (
    {"tipo": "corners_over_8_5", "etiqueta": "+8.5 Córners", "linea": 8.5, "clave": "corners", "unidad": "córners"},
    {"tipo": "goles_over_2_5", "etiqueta": "Over 2.5 Goles", "linea": 2.5, "clave": "goles", "unidad": "goles"},
    {"tipo": "tarjetas_over_4_5", "etiqueta": "Over 4.5 Tarjetas", "linea": 4.5, "clave": "tarjetas", "unidad": "tarjetas"},
    {"tipo": "tiros_over_8_5", "etiqueta": "Over 8.5 Tiros a Puerta", "linea": 8.5, "clave": "tiros_a_puerta", "unidad": "tiros a puerta"},
    {"tipo": "doble_oportunidad_1x", "etiqueta": "Doble Oportunidad 1X", "linea": None, "clave": "doble_oportunidad", "unidad": ""},
)

# Promedios base para ligas sin muestra propia; se sustituyen por datos del partido cuando existen.
PROMEDIOS_LIGA = {
    "primera a": {"corners": 9.2, "goles": 2.50, "tarjetas": 4.6, "tiros_a_puerta": 8.8, "over25": 0.46, "goles_local": 1.42, "goles_visitante": 1.08},
    "primera b": {"corners": 9.3, "goles": 2.40, "tarjetas": 5.0, "tiros_a_puerta": 8.5, "over25": 0.43, "goles_local": 1.38, "goles_visitante": 1.02},
    "jamaica": {"corners": 9.0, "goles": 2.80, "tarjetas": 3.8, "tiros_a_puerta": 8.5, "over25": 0.48, "goles_local": 1.55, "goles_visitante": 1.25},
    "default": {"corners": 9.2, "goles": 2.50, "tarjetas": 4.6, "tiros_a_puerta": 8.8, "over25": 0.45, "goles_local": 1.42, "goles_visitante": 1.08},
}


def _liga_key(partido: Dict[str, object]) -> str:
    liga = "{} {}".format(partido.get("liga", ""), partido.get("liga_api", "")).casefold()
    if "jamaica" in liga:
        return "jamaica"
    if "primera b" in liga or "categoría primera b" in liga or partido.get("league_id") == 240:
        return "primera b"
    if "primera a" in liga or partido.get("league_id") == 239:
        return "primera a"
    return "default"


def promedio_liga_mercado(partido: Dict[str, object], tipo: str) -> float:
    clave = {
        "corners_over_8_5": "corners",
        "goles_over_2_5": "goles",
        "tarjetas_over_4_5": "tarjetas",
        "tiros_over_8_5": "tiros_a_puerta",
        "doble_oportunidad_1x": "home_1x",
    }.get(tipo, "corners")
    liga = PROMEDIOS_LIGA[_liga_key(partido)]
    if clave == "home_1x":
        return probabilidad_doble_oportunidad_1x(liga["goles_local"], liga["goles_visitante"])
    return float(liga[clave])


def _perfiles(partido: Dict[str, object]) -> Tuple[Dict[str, object], Dict[str, object]]:
    local = partido.get("analisis_10anos_local", {})
    visitante = partido.get("analisis_10anos_vis", {})
    return (local if isinstance(local, dict) else {}, visitante if isinstance(visitante, dict) else {})


def _muestra(perfil: Dict[str, object]) -> int:
    valor = _numero(perfil, "total_partidos_10anos", "total_partidos", "partidos_historicos", "partidos")
    if valor is not None:
        return max(0, int(valor))
    años = _numero(perfil, "anios_historico", "años_historico", "years_of_data", "temporadas")
    return max(0, int(round((años or 0) * 25)))


def _completo(perfil: Dict[str, object]) -> bool:
    años = _numero(perfil, "anios_historico", "años_historico", "years_of_data", "temporadas") or 0
    return _muestra(perfil) >= 100 or años >= 5


def _datos_usados(partido: Dict[str, object]) -> Tuple[str, str, str, int]:
    local, visitante = _perfiles(partido)
    muestras = [_muestra(local), _muestra(visitante)]
    validas = [n for n in muestras if n >= 20]
    liga_nombre = "Primera B" if _liga_key(partido) == "primera b" else "Primera A" if _liga_key(partido) == "primera a" else "Jamaica" if _liga_key(partido) == "jamaica" else str(partido.get("liga") or "la liga")
    if _completo(local) and _completo(visitante):
        return "10 años completos", "Alta", "Datos: 10 años completos", min(muestras)
    if validas and all(n >= 20 for n in muestras):
        n = int(sum(muestras) / len(muestras))
        años = max(1, round(n / 25))
        badge = "Datos: {} años / {} partidos - Muestra parcial".format(años, n)
        return "{} años - {} partidos".format(años, n), "Media", badge, n
    rival = max(muestras)
    return "Promedio liga{}".format(" + rival" if rival >= 20 else ""), "Baja", "Datos: Sin histórico propio, usamos promedio liga {}".format(liga_nombre), rival


def _prob_liga(partido: Dict[str, object], market: Dict[str, object]) -> float:
    tipo = str(market["tipo"])
    liga = PROMEDIOS_LIGA[_liga_key(partido)]
    if tipo == "goles_over_2_5":
        return float(liga["over25"])
    if tipo == "doble_oportunidad_1x":
        return promedio_liga_mercado(partido, tipo)
    return probabilidad_poisson_over(float(liga[market["clave"]]), float(market["linea"]))


def probabilidad_poisson_over(media: float, linea: float) -> float:
    """Estima P(total > línea) con una distribución Poisson."""
    if media < 0:
        raise ValueError("La media histórica no puede ser negativa")
    ultimo_perdedor = int(linea)
    probabilidad_under_o_push = sum(
        exp(-media) * (media ** goles) / factorial(goles)
        for goles in range(ultimo_perdedor + 1)
    )
    return min(1.0, max(0.0, 1.0 - probabilidad_under_o_push))


def _poisson_probs(media: float, maximo: int = 20) -> List[float]:
    return [exp(-media) * (media ** goles) / factorial(goles) for goles in range(maximo + 1)]


def probabilidad_doble_oportunidad_1x(media_local: float, media_visitante: float) -> float:
    """Estima P(local gana o empata) a partir de goles esperados históricos."""
    local = _poisson_probs(max(0.0, media_local))
    visitante = _poisson_probs(max(0.0, media_visitante))
    return min(1.0, sum(
        p_local * p_visita
        for gl, p_local in enumerate(local)
        for gv, p_visita in enumerate(visitante)
        if gl >= gv
    ))


def _numero(datos: object, *claves: str) -> Optional[float]:
    if not isinstance(datos, dict):
        return None
    for clave in claves:
        valor = datos.get(clave)
        try:
            if valor is not None:
                return float(valor)
        except (TypeError, ValueError):
            continue
    return None


def _frecuencia_over25(partido: Dict[str, object]) -> Optional[Tuple[float, str]]:
    local = partido.get("analisis_10anos_local", {})
    visitante = partido.get("analisis_10anos_vis", {})
    porcentajes = []
    motivos = []
    for etiqueta, perfil in (("Local", local), ("Visitante", visitante)):
        if isinstance(perfil, dict) and perfil.get("over25_pct") is not None:
            porcentaje = float(perfil["over25_pct"])
            porcentajes.append(porcentaje / 100.0)
            motivos.append("{}: Over 2.5 {:.1f}% de {} partidos".format(
                etiqueta, porcentaje, perfil.get("total_partidos_10anos", "?")))
    if len(porcentajes) != 2:
        return None
    return sum(porcentajes) / len(porcentajes), " · ".join(motivos)


def _fecha_calibracion(partido: Dict[str, object]) -> Optional[date]:
    texto = str(partido.get("fecha_local") or partido.get("fecha") or "")
    try:
        fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        if fecha.tzinfo is not None:
            fecha = fecha.astimezone(ZoneInfo("America/Bogota"))
        return fecha.date()
    except ValueError:
        return None


def _media_mercado(partido: Dict[str, object], clave: str) -> Optional[float]:
    aliases = {
        "corners": ("promedio_total_10anos", "total_corners", "promedio_total", "promedio"),
        "tarjetas": ("promedio_total_10anos", "total_tarjetas", "promedio_total", "promedio"),
        "tiros_a_puerta": ("promedio_total_10anos", "total_tiros_a_puerta", "promedio_total", "promedio"),
    }
    analisis = partido.get("analisis", {})
    media = _numero(analisis, "total_{}".format(clave), "{}_total_10anos".format(clave))
    if media is not None:
        return media
    fuente = partido.get(clave)
    if isinstance(analisis, dict) and isinstance(analisis.get(clave), dict):
        fuente = analisis[clave]
    return _numero(fuente, *aliases[clave])


def _cuota_partido(partido: Dict[str, object], market: Dict[str, object]) -> Optional[float]:
    tipo = str(market["tipo"])
    keys = {
        "corners_over_8_5": ("corners_over_8_5", "cuota_over_8_5_corners", "cuota_corners_8_5"),
        "goles_over_2_5": ("goles_over_2_5", "cuota_over_2_5", "cuota_goles_2_5"),
        "tarjetas_over_4_5": ("tarjetas_over_4_5", "cuota_over_4_5", "cuota_tarjetas_4_5"),
        "tiros_over_8_5": ("tiros_over_8_5", "cuota_over_8_5_tiros", "cuota_tiros_8_5"),
        "doble_oportunidad_1x": ("doble_oportunidad_1x", "cuota_1x", "1x"),
    }[tipo]
    for raiz in (partido.get("odds"), partido.get("cuotas"), partido.get("mercados")):
        if not isinstance(raiz, dict):
            continue
        for key in (tipo,) + keys:
            valor = raiz.get(key)
            if isinstance(valor, dict):
                valor = valor.get("over") or valor.get("cuota_over") or valor.get("cuota") or valor.get("odd")
            try:
                if valor is not None and float(valor) > 1:
                    return float(valor)
            except (TypeError, ValueError):
                pass
    return None


def _probabilidad_mercado_cuota(partido: Dict[str, object], market: Dict[str, object]) -> Tuple[Optional[float], Optional[float], str]:
    """Extract the offered over price and a no-vig probability when both sides exist."""
    cuota = _cuota_partido(partido, market)
    tipo = str(market["tipo"])
    claves = {
        "corners_over_8_5": ("corners_over_8_5", "cuota_over_8_5_corners", "cuota_corners_8_5"),
        "goles_over_2_5": ("goles_over_2_5", "cuota_over_2_5", "cuota_goles_2_5"),
        "tarjetas_over_4_5": ("tarjetas_over_4_5", "cuota_over_4_5", "cuota_tarjetas_4_5"),
        "tiros_over_8_5": ("tiros_over_8_5", "cuota_over_8_5_tiros", "cuota_tiros_8_5"),
        "doble_oportunidad_1x": ("doble_oportunidad_1x", "cuota_1x", "1x"),
    }[tipo]
    for raiz in (partido.get("odds"), partido.get("cuotas"), partido.get("mercados")):
        if not isinstance(raiz, dict):
            continue
        for clave in (tipo,) + claves:
            valor = raiz.get(clave)
            if not isinstance(valor, dict):
                continue
            fuente = str(valor.get("source") or valor.get("fuente") or "")
            justa = valor.get("probabilidad_sin_margen") or valor.get("probabilidad_justa")
            over = valor.get("over") or valor.get("cuota_over") or valor.get("cuota") or valor.get("odd")
            under = valor.get("under") or valor.get("cuota_under")
            try:
                if over is not None and under is not None:
                    return cuota, probabilidad_implicita_sin_margen(float(over), float(under)), fuente
            except (TypeError, ValueError):
                continue
    return cuota, None, "Cuota observada sin mercado pareado"


def _instante_partido_utc(partido: Dict[str, object]) -> Optional[datetime]:
    for campo in ("fecha", "fecha_local"):
        try:
            instante = datetime.fromisoformat(str(partido.get(campo) or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if instante.tzinfo is None:
            continue
        return instante.astimezone(timezone.utc)
    return None


def _cuota_identidad_verificada(partido: Dict[str, object], market: Dict[str, object]) -> bool:
    """Require complete source evidence before any economic comparison is evaluable."""
    if partido.get("fixture_id") is None:
        return False
    tipo = str(market["tipo"])
    expected_line = market.get("linea")
    for root in (partido.get("odds"), partido.get("cuotas"), partido.get("mercados")):
        if not isinstance(root, dict):
            continue
        raw = root.get(tipo)
        if not isinstance(raw, dict):
            continue
        market_id = raw.get("mercado_id") or raw.get("market_id") or raw.get("tipo")
        if str(market_id or "") != tipo:
            continue
        try:
            line_matches = expected_line is None and raw.get("linea") is None
            if expected_line is not None:
                line_matches = abs(float(raw.get("linea")) - float(expected_line)) <= 1e-9
        except (TypeError, ValueError):
            line_matches = False
        if not line_matches:
            continue
        if str(raw.get("periodo") or "") != "reglamentario_90m":
            continue
        if not (raw.get("bookmaker_id") or raw.get("bookmaker_name")):
            continue
        try:
            captured = datetime.fromisoformat(str(raw.get("capturada_en") or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if captured.tzinfo is None:
            continue
        kickoff = _instante_partido_utc(partido)
        if kickoff is None or captured.astimezone(timezone.utc) >= kickoff:
            continue
        if raw.get("reglas_liquidacion_verificadas") is not True:
            continue
        try:
            over, under = float(raw.get("over")), float(raw.get("under"))
        except (TypeError, ValueError):
            continue
        if over > 1 and under > 1 and raw.get("cuota_estimada") is not True:
            return True
    return False


def _probabilidad_mercado(partido: Dict[str, object], market: Dict[str, object], historial: object = None) -> Tuple[float, str, bool, str, int]:
    tipo = market["tipo"]
    local, visitante = _perfiles(partido)
    p_liga = _prob_liga(partido, market)
    modelo = ""
    observaciones_modelo = 0
    fecha_referencia = _fecha_calibracion(partido)
    if tipo == "goles_over_2_5":
        liga = PROMEDIOS_LIGA[_liga_key(partido)]
        media_local, media_visitante, detalle_fuerzas, muestras_defensa = fuerzas_goles(
            partido, local, visitante, liga["goles_local"], liga["goles_visitante"], historial, fecha_referencia,
        )
        p_equipo = probabilidad_poisson_over(media_local + media_visitante, 2.5)
        rho, observaciones_modelo = parametro_dependencia_goles(
            historial, fecha_referencia, str(partido.get("liga") or ""), liga["goles_local"], liga["goles_visitante"], partido.get("league_id"), partido.get("pais"),
        )
        dependencia = "dependencia Dixon-Coles rho={:.3f} ({} marcadores)".format(rho, observaciones_modelo) if rho is not None else "Dixon-Coles pendiente de muestra suficiente ({} marcadores)".format(observaciones_modelo)
        motivo = "Goles esperados {:.2f}-{:.2f}; {} · {}".format(media_local, media_visitante, detalle_fuerzas, dependencia)
        modelo = "Poisson de goles por ataque/defensa, prior de liga"
        estimada = True
    elif tipo == "doble_oportunidad_1x":
        liga = PROMEDIOS_LIGA[_liga_key(partido)]
        media_local, media_visitante, detalle_fuerzas, _ = fuerzas_goles(
            partido, local, visitante, liga["goles_local"], liga["goles_visitante"], historial, fecha_referencia,
        )
        rho, observaciones_modelo = parametro_dependencia_goles(
            historial, fecha_referencia, str(partido.get("liga") or ""), liga["goles_local"], liga["goles_visitante"], partido.get("league_id"), partido.get("pais"),
        )
        p_equipo = probabilidad_1x_dixon_coles(media_local, media_visitante, rho)
        detalle_dependencia = "Dixon-Coles rho={:.3f}".format(rho) if rho is not None else "independencia provisional ({} marcadores; insuficientes para estimar Dixon-Coles)".format(observaciones_modelo)
        motivo = "Probabilidad 1X con goles esperados {:.2f}-{:.2f}; {}; {}".format(media_local, media_visitante, detalle_fuerzas, detalle_dependencia)
        estimada = True
        modelo = "Marcador conjunto Dixon-Coles sobre fuerzas ofensivas/defensivas"
    else:
        media_liga = float(PROMEDIOS_LIGA[_liga_key(partido)][market["clave"]])
        media, muestras_equipos, fuente_media = media_cuenta_jerarquica_equipos(
            media_liga, historial, str(tipo), partido.get("local_id"), partido.get("local"),
            partido.get("visitante_id"), partido.get("visitante"), fecha_referencia,
            str(partido.get("liga") or ""), partido.get("league_id"), partido.get("pais"),
        )
        p_equipo, modelo, muestras_liga = probabilidad_over_conteo(
            media, float(market["linea"]), historial, str(tipo), fecha_referencia, str(partido.get("liga") or ""), partido.get("league_id"), partido.get("pais"),
        )
        observaciones_modelo = max(muestras_equipos, muestras_liga)
        fuente = partido.get(str(market["clave"]), {})
        if isinstance(partido.get("analisis"), dict):
            fuente = partido["analisis"].get(str(market["clave"]), fuente)
        dato = fuente.get("dato") if isinstance(fuente, dict) else None
        motivo = "Media {:.2f} {}; {} con {} resultados de mercado y {} muestras por equipo; {}".format(
            media, market["unidad"], modelo, muestras_liga, muestras_equipos, fuente_media,
        )
        if dato:
            motivo += " · {}".format(dato)
        estimada = True

    probabilidad = p_equipo
    return min(1.0, max(0.0, probabilidad)), motivo, estimada, modelo, observaciones_modelo


def calcular_picks_valor_partido(partido: Dict[str, object], historial: object = None) -> List[Dict[str, object]]:
    # DIFERENCIACIÓN EDGE-LATAM: SIEMPRE MOSTRAR TODO
    candidatos = []
    for market in MERCADOS:
        calculo = _probabilidad_mercado(partido, market, historial)
        cuota, implicita_justa, fuente_cuota = _probabilidad_mercado_cuota(partido, market)
        cuota_estimada = cuota is None
        if cuota is None:
            cuota = CUOTAS_REFERENCIA[market["tipo"]]
        implicita = implicita_justa if implicita_justa is not None else 1.0 / cuota
        identidad_cuota_verificada = _cuota_identidad_verificada(partido, market)
        comparacion_estimada = not identidad_cuota_verificada
        probabilidad_base, motivo, probabilidad_estimada, modelo, observaciones_modelo = calculo
        probabilidad, observaciones_calibracion, calibracion_activa, motivo_calibracion = calibrar_probabilidad_detallada(
            probabilidad_base, str(market["tipo"]), historial, _instante_partido_utc(partido),
        )
        if calibracion_activa:
            motivo += " · Calibración superó el backtest cronológico con {} resultados verificados".format(observaciones_calibracion)
        edge = probabilidad - implicita
        edge_sin_margen = edge if identidad_cuota_verificada and implicita_justa is not None else None
        probabilidad_equilibrio = (1.0 / cuota) if not cuota_estimada else None
        edge_equilibrio = (probabilidad - probabilidad_equilibrio) if probabilidad_equilibrio is not None else None
        valor_esperado = (probabilidad * cuota - 1.0) if identidad_cuota_verificada else None
        _, confianza, badge_datos, n_muestra = _datos_usados(partido)
        # Kelly sizing is suspended during the scientific validation phase.
        stake_pct = 0.0
        tiene_valor = bool(identidad_cuota_verificada and edge_sin_margen is not None and edge_sin_margen >= EDGE_MINIMO)
        candidatos.append({
            "tipo": market["tipo"],
            "modelo_version": MODELO_VERSION,
            "integridad_version": INTEGRIDAD_VERSION,
            "mercado": market["etiqueta"],
            "linea": market["linea"],
            "probabilidad_real": probabilidad,
            "probabilidad_real_pct": probabilidad * 100.0 if probabilidad is not None else None,
            "probabilidad_base": probabilidad_base,
            "calibracion_observaciones": observaciones_calibracion,
            "calibracion_activa": calibracion_activa,
            "probabilidad_estimada": probabilidad_estimada,
            "modelo_probabilidad": modelo,
            "muestras_modelo_oficiales": observaciones_modelo,
            "probabilidad_implicita": implicita,
            "probabilidad_implicita_pct": implicita * 100.0,
            "probabilidad_referencia_edge": implicita,
            "edge_base_tipo": (
                "MERCADO_SIN_MARGEN_VERIFICADO" if identidad_cuota_verificada and implicita_justa is not None
                else "MERCADO_SIN_MARGEN_NO_VALIDADO" if implicita_justa is not None
                else "CUOTA_ESTIMADA" if cuota_estimada
                else "PROBABILIDAD_IMPLICITA_BRUTA"
            ),
            "probabilidad_mercado_sin_margen": implicita_justa if identidad_cuota_verificada else None,
            "comparacion_estimada": comparacion_estimada,
            "cuota_fuente": fuente_cuota,
            "edge": edge,
            "edge_pct": edge * 100.0 if edge is not None else None,
            "edge_mercado_sin_margen": edge_sin_margen,
            "edge_mercado_sin_margen_pp": edge_sin_margen * 100.0 if edge_sin_margen is not None else None,
            "probabilidad_equilibrio_cuota": probabilidad_equilibrio,
            "edge_probabilidad_equilibrio": edge_equilibrio,
            "valor_esperado_teorico": valor_esperado,
            "comparacion_economica": "EVALUABLE" if identidad_cuota_verificada else "NO_EVALUABLE",
            "identidad_mercado_verificada": identidad_cuota_verificada,
            "motivo_no_evaluable": None if identidad_cuota_verificada else "Faltan correspondencia, periodo, casa, fecha o reglas de liquidación verificables.",
            "tiene_valor": tiene_valor,
            "estado_valor": "VALOR" if tiene_valor else "SIN VALOR",
            "cuota": cuota,
            "cuota_estimada": cuota_estimada,
            "stake_pct": stake_pct,
            "stake_estado": "SUSPENDIDO_FASE_EXPERIMENTAL",
            "confianza": "NO_ESTIMADA",
            "nivel_disponibilidad_datos": confianza or "Media",
            "confianza_predictiva": "NO_ESTIMADA",
            "nota_confianza": "La cobertura histórica y el tamaño de muestra describen disponibilidad; no garantizan precisión predictiva.",
            "datos_usados": _datos_usados(partido)[0],
            "badge_datos": badge_datos,
            "partidos_muestra": n_muestra,
            "motivo": motivo,
            "motivo_calibracion": motivo_calibracion,
        })
    return sorted(candidatos, key=lambda pick: pick["edge"] if pick["edge"] is not None else -1.0, reverse=True)


def seleccionar_picks_dia(partidos: List[Dict[str, object]], historial: object = None) -> int:
    cantidad = 0
    for partido in partidos:
        partido["picks_valor"] = calcular_picks_valor_partido(partido, historial)
        cantidad += sum(1 for pick in partido["picks_valor"] if pick["tiene_valor"])
        if not any(pick["tiene_valor"] for pick in partido["picks_valor"]):
            partido["mensaje"] = "Sin valor en este partido - la casa ya lo vio"
        else:
            partido.pop("mensaje", None)
    return cantidad


def liquidar_picks_finalizados(partido: Dict[str, object], resultado: Optional[Dict[str, object]] = None) -> None:
    """Liquida por marcador o estadística oficial, solo si el partido terminó."""
    picks = partido.get("picks_valor", [])
    if not isinstance(picks, list):
        return
    fuente = resultado or {}
    estado = str(fuente.get("estado", partido.get("estado", ""))).casefold()
    estados_finales = {"finalizado", "ft", "finished", "aet", "pen"}
    if estado not in estados_finales and not partido.get("es_finalizado"):
        return
    if fuente.get("fuente") != "API-Football":
        for pick in picks:
            if isinstance(pick, dict):
                pick["resultado_pick"] = "PENDIENTE"
                pick["resultado_nota"] = "Esperando resultado oficial API-Football"
                pick["resultado_estimado"] = False
                pick.pop("resultado_fuente", None)
        return
    goles_local = fuente.get("marcador_local", partido.get("goles_local"))
    goles_visitante = fuente.get("marcador_visitante", partido.get("goles_visitante"))
    disponible_en = fuente.get("consultado_en") or datetime.now(timezone.utc).isoformat()
    for pick in picks:
        tipo = pick.get("tipo")
        if tipo == "goles_over_2_5" and goles_local is not None and goles_visitante is not None:
            total = float(goles_local) + float(goles_visitante)
            pick["resultado_pick"] = "GANADO" if total > float(pick["linea"]) else "PERDIDO"
            pick["total_real"] = total
        elif tipo == "doble_oportunidad_1x" and goles_local is not None and goles_visitante is not None:
            pick["resultado_pick"] = "GANADO" if float(goles_local) >= float(goles_visitante) else "PERDIDO"
            pick["marcador_final"] = "{}-{}".format(goles_local, goles_visitante)
        elif tipo == "doble_oportunidad_1x":
            if goles_local is None or goles_visitante is None:
                pick["resultado_pick"] = "PENDIENTE"
                pick["resultado_nota"] = "Esperando marcador oficial API-Football"
                pick["resultado_estimado"] = False
                continue
            pick["resultado_pick"] = "GANADO" if float(goles_local) >= float(goles_visitante) else "PERDIDO"
            pick["marcador_final"] = "{}-{}".format(goles_local, goles_visitante)
        else:
            clave_stats = {
                "corners_over_8_5": "corners_total",
                "tarjetas_over_4_5": "tarjetas_total",
                "tiros_over_8_5": "tiros_a_puerta_total",
            }
            clave = clave_stats.get(str(tipo))
            if clave and fuente.get(clave) is not None:
                total = float(fuente[clave])
                pick["resultado_pick"] = "GANADO" if total > float(pick["linea"]) else "PERDIDO"
                pick["total_real"] = total
            else:
                pick["resultado_pick"] = "PENDIENTE"
                pick["resultado_nota"] = "Esperando estadística oficial API-Football"
                pick["resultado_estimado"] = False
                continue
        pick["resultado_fuente"] = "API-Football"
        pick["resultado_estimado"] = False
        pick["resultado_disponible_en"] = disponible_en
