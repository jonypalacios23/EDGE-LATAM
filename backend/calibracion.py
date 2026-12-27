from __future__ import annotations

from datetime import date, datetime, time, timezone
from math import exp
from typing import Dict, List, Optional, Tuple

if __package__:
    from .modelos_probabilidad import MODELO_VERSION
else:
    from modelos_probabilidad import MODELO_VERSION


MIN_MUESTRAS = 100
MIN_ENTRENAMIENTO = 50
FUERZA_PRIOR = 30.0
ANCHO_BANDA = 0.08
VIDA_MEDIA_DIAS = 730.0
INTEGRIDAD_VERSION = "edge-latam-integridad-b1.1"
LINEAS_V1 = {
    "corners_over_8_5": 8.5,
    "goles_over_2_5": 2.5,
    "tarjetas_over_4_5": 4.5,
    "tiros_over_8_5": 8.5,
    "doble_oportunidad_1x": None,
}
_MOTIVO_SIN_CALIBRACION = "Sin calibración: falta snapshot prepartido verificable, resultado oficial temporalmente elegible o muestra suficiente. Se conserva la probabilidad base."


def _utc(value: object) -> Optional[datetime]:
    if value is None or value == "":
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _corte(value: object) -> Optional[datetime]:
    if isinstance(value, datetime):
        return _utc(value) if value.tzinfo else None
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=timezone.utc)
    return _utc(value)


def _fecha_partido(partido: Dict[str, object]) -> Optional[datetime]:
    return _utc(partido.get("fecha")) or _utc(partido.get("fecha_local"))


def _misma_linea(a: object, b: object) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(float(a) - float(b)) <= 1e-9
    except (TypeError, ValueError):
        return False


def _observaciones(
    historial: object,
    mercado: str,
    corte_entrenamiento: object = None,
) -> List[Tuple[float, int, datetime, datetime]]:
    """Only unique, version-compatible, provably pre-match snapshots can train calibration.

    A result is eligible only when its explicit availability timestamp predates the
    forecast cutoff. Generic `actualizado_en` timestamps are intentionally not used.
    """
    if not isinstance(historial, list):
        return []
    corte = _corte(corte_entrenamiento)
    if corte is None:
        return []
    line_required = LINEAS_V1.get(mercado, "__unsupported__")
    observaciones: Dict[str, Tuple[float, int, datetime, datetime]] = {}
    conflictos = set()
    for partido in historial:
        if not isinstance(partido, dict) or not partido.get("es_finalizado"):
            continue
        kickoff = _fecha_partido(partido)
        if kickoff is None:
            continue
        snapshots = partido.get("predicciones")
        picks = partido.get("picks_valor")
        if not isinstance(snapshots, list) or not isinstance(picks, list):
            continue
        for snapshot in snapshots:
            if not isinstance(snapshot, dict):
                continue
            captured = _utc(snapshot.get("capturado_en"))
            snapshot_id = str(snapshot.get("snapshot_id") or "")
            if (
                not snapshot_id
                or not partido.get("fixture_id")
                or str(snapshot.get("fixture_id") or partido.get("fixture_id")) != str(partido.get("fixture_id"))
                or snapshot.get("pre_partido") is not True
                or captured is None
                or captured >= kickoff
                or captured >= corte
                or str(snapshot.get("modelo_version") or "") != MODELO_VERSION
                or str(snapshot.get("integridad_version") or "") != INTEGRIDAD_VERSION
            ):
                continue
            markets = snapshot.get("mercados")
            if not isinstance(markets, list):
                continue
            for market in markets:
                if not isinstance(market, dict) or market.get("tipo") != mercado:
                    continue
                if not _misma_linea(market.get("linea"), line_required):
                    continue
                try:
                    probability = float(market.get("probabilidad_base"))
                except (TypeError, ValueError):
                    continue
                if not 0.0 < probability < 1.0:
                    continue
                matching = [
                    pick for pick in picks
                    if isinstance(pick, dict)
                    and pick.get("tipo") == mercado
                    and _misma_linea(pick.get("linea"), line_required)
                    and pick.get("resultado_estimado") is False
                    and pick.get("resultado_fuente") in {"API-Football", "API Football"}
                    and pick.get("resultado_pick") in {"GANADO", "PERDIDO"}
                    and (
                        _utc(pick.get("resultado_disponible_en")) is not None
                        and _utc(pick.get("resultado_disponible_en")) < corte
                    )
                ]
                if len(matching) != 1:
                    continue
                result_available = _utc(
                    matching[0].get("resultado_disponible_en")
                    or market.get("resultado_disponible_en")
                    or partido.get("resultado_disponible_en")
                )
                if result_available is None or result_available >= corte or result_available < kickoff:
                    continue
                key = snapshot_id + ":" + mercado + ":" + str(line_required)
                row = (probability, int(matching[0]["resultado_pick"] == "GANADO"), kickoff, result_available)
                if key in observaciones and observaciones[key] != row:
                    conflictos.add(key)
                else:
                    observaciones[key] = row
    for key in conflictos:
        observaciones.pop(key, None)
    return list(observaciones.values())


def _posterior(probabilidad: float, observaciones: List[Tuple[float, int, datetime, datetime]], fecha: date) -> float:
    suma_pesos = 0.0
    suma_aciertos = 0.0
    for estimacion, acierto, fecha_observacion, _resultado_disponible in observaciones:
        distancia = (estimacion - probabilidad) / ANCHO_BANDA
        peso_probabilidad = exp(-0.5 * distancia * distancia)
        edad_dias = max(0, (fecha - fecha_observacion.date()).days) if fecha_observacion else 0
        peso_recencia = 0.5 ** (edad_dias / VIDA_MEDIA_DIAS)
        peso = peso_probabilidad * peso_recencia
        suma_pesos += peso
        suma_aciertos += peso * acierto
    if suma_pesos < 5.0:
        return probabilidad
    return min(1.0, max(0.0, (FUERZA_PRIOR * probabilidad + suma_aciertos) / (FUERZA_PRIOR + suma_pesos)))


def calibrar_probabilidad_detallada(
    probabilidad_base: float,
    mercado: str,
    historial: object,
    fecha_referencia: object = None,
) -> Tuple[float, int, bool, str]:
    p = min(1.0, max(0.0, float(probabilidad_base)))
    corte = _corte(fecha_referencia)
    if corte is None:
        return p, 0, False, _MOTIVO_SIN_CALIBRACION
    muestra = _observaciones(historial, mercado, corte)
    if len(muestra) < MIN_MUESTRAS:
        return p, len(muestra), False, _MOTIVO_SIN_CALIBRACION
    muestra.sort(key=lambda item: item[2])
    corte_idx = max(MIN_ENTRENAMIENTO, int(len(muestra) * 0.75))
    entrenamiento, validacion = muestra[:corte_idx], muestra[corte_idx:]
    if len(entrenamiento) < MIN_ENTRENAMIENTO or len(validacion) < 20:
        return p, len(muestra), False, _MOTIVO_SIN_CALIBRACION
    brier_base = 0.0
    brier_calibrada = 0.0
    for p_observado, acierto, kickoff, _result_available in validacion:
        referencia = kickoff.date()
        entrenamiento_temporal = [
            dato for dato in entrenamiento
            if dato[2] < kickoff and dato[3] < kickoff
        ]
        p_ajustada = _posterior(p_observado, entrenamiento_temporal, referencia)
        brier_base += (p_observado - acierto) ** 2
        brier_calibrada += (p_ajustada - acierto) ** 2
    if brier_calibrada >= brier_base * 0.995:
        return p, len(muestra), False, "Sin calibración: el backtest temporal no mejoró el Brier Score; se conserva la probabilidad base."
    return _posterior(p, muestra, corte.date()), len(muestra), True, "Calibración temporal validada con snapshots compatibles y resultados oficiales disponibles al corte."


def calibrar_probabilidad(
    probabilidad_base: float,
    mercado: str,
    historial: object,
    fecha_referencia: object = None,
) -> Tuple[float, int, bool]:
    """Compatibility wrapper; unsafe or insufficient evidence returns the base probability."""
    p, n, activa, _ = calibrar_probabilidad_detallada(probabilidad_base, mercado, historial, fecha_referencia)
    return p, n, activa


def metricas_calibracion(historial: object, fecha_referencia: object = None) -> Dict[str, int]:
    tipos = tuple(LINEAS_V1)
    return {tipo: len(_observaciones(historial, tipo, fecha_referencia)) for tipo in tipos}
