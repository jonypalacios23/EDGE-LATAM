from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

if __package__:
    from .modelos_probabilidad import MODELO_VERSION
else:
    from modelos_probabilidad import MODELO_VERSION

MERCADOS_EVALUABLES = (
    "corners_over_8_5",
    "goles_over_2_5",
    "tarjetas_over_4_5",
    "tiros_over_8_5",
    "doble_oportunidad_1x",
)
MIN_MUESTRA_CONTEO = 30
MIN_MUESTRA_PILOTO = 385


def crear_snapshot(
    partido: Dict[str, object],
    ahora: Optional[datetime] = None,
    tipo_captura: str = "primera_sugerencia",
) -> Optional[Dict[str, object]]:
    picks = partido.get("picks_valor")
    if not isinstance(picks, list) or not picks:
        return None
    capturado = (ahora or datetime.now(timezone.utc)).astimezone(timezone.utc)
    minutos_antes_inicio = None
    try:
        inicio = datetime.fromisoformat(str(partido.get("fecha", "")).replace("Z", "+00:00"))
        if inicio.tzinfo is None:
            inicio = inicio.replace(tzinfo=timezone.utc)
        inicio = inicio.astimezone(timezone.utc)
        minutos_antes_inicio = (inicio - capturado).total_seconds() / 60.0
        pre_partido = minutos_antes_inicio > 0
    except ValueError:
        pre_partido = False
    cuotas = partido.get("odds") if isinstance(partido.get("odds"), dict) else {}
    mercados = []
    for pick in picks:
        if not isinstance(pick, dict):
            continue
        tipo = str(pick.get("tipo", ""))
        cuota_raw = cuotas.get(tipo, {}) if isinstance(cuotas, dict) else {}
        cuota_raw = cuota_raw if isinstance(cuota_raw, dict) else {}
        cuota = cuota_raw.get("over") or pick.get("cuota")
        prob_mercado = cuota_raw.get("probabilidad_sin_margen")
        try:
            cuota_num = float(cuota) if cuota is not None else None
        except (TypeError, ValueError):
            cuota_num = None
        try:
            prob_mercado_num = float(prob_mercado) if prob_mercado is not None else None
        except (TypeError, ValueError):
            prob_mercado_num = None
        cuota_real_pareada = (
            cuota_num is not None and cuota_num > 1
            and prob_mercado_num is not None and 0 < prob_mercado_num < 1
            and pick.get("comparacion_estimada") is False
            and pick.get("cuota_estimada") is False
        )
        mercados.append({
            "tipo": tipo,
            "linea": pick.get("linea"),
            "probabilidad_modelo": pick.get("probabilidad_real", pick.get("probabilidad_base")),
            "probabilidad_base": pick.get("probabilidad_base"),
            "probabilidad_mercado_sin_margen": prob_mercado_num,
            "cuota_ofrecida": cuota_num,
            "cuota_opuesta": cuota_raw.get("under"),
            "fuente_cuotas": cuota_raw.get("source"),
            "cuotas_reales_pareadas": bool(cuota_real_pareada),
            "edge": pick.get("edge"),
            "recomendacion": "APUESTA" if pick.get("tiene_valor") else "NO_APUESTA",
            "comparacion_estimada": bool(pick.get("comparacion_estimada", True)),
        })
    mercados.sort(key=lambda mercado: mercado["tipo"])
    version = str(partido.get("modelo_version") or MODELO_VERSION)
    fuente = {
        "fixture_id": partido.get("fixture_id"),
        "modelo_version": version,
        "pre_partido": pre_partido,
        "tipo_captura": tipo_captura,
        "mercados": mercados,
    }
    serializado = json.dumps(fuente, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    huella = hashlib.sha256(serializado.encode("utf-8")).hexdigest()
    return {
        "snapshot_id": huella,
        "capturado_en": capturado.isoformat(),
        "modelo_version": version,
        "pre_partido": pre_partido,
        "tipo_captura": tipo_captura,
        "minutos_antes_inicio": round(minutos_antes_inicio, 1) if minutos_antes_inicio is not None else None,
        "mercados": mercados,
    }


def _resultado_oficial(picks: object) -> Dict[str, Dict[str, object]]:
    salida = {}
    if not isinstance(picks, list):
        return salida
    for pick in picks:
        if not isinstance(pick, dict):
            continue
        if (
            pick.get("resultado_estimado") is False
            and pick.get("resultado_fuente") in {"API-Football", "API Football"}
            and pick.get("resultado_pick") in {"GANADO", "PERDIDO"}
        ):
            salida[str(pick.get("tipo"))] = pick
    return salida


def _brier(pares: List[Tuple[float, int]]) -> Optional[float]:
    if not pares:
        return None
    return sum((probabilidad - acierto) ** 2 for probabilidad, acierto in pares) / len(pares)


def _comparar_brier(pares: List[Tuple[float, float, int]]) -> Dict[str, object]:
    if not pares:
        return {
            "brier_modelo_con_cuotas_pareadas": None,
            "brier_mercado_sin_margen": None,
            "diferencia_brier_modelo_menos_mercado": None,
            "intervalo_diferencia_brier_95_aproximado": None,
        }
    errores_modelo = [(p_modelo - resultado) ** 2 for p_modelo, _, resultado in pares]
    errores_mercado = [(p_mercado - resultado) ** 2 for _, p_mercado, resultado in pares]
    diferencias = [modelo - mercado for modelo, mercado in zip(errores_modelo, errores_mercado)]
    media = sum(diferencias) / len(diferencias)
    if len(diferencias) > 1:
        varianza = sum((valor - media) ** 2 for valor in diferencias) / (len(diferencias) - 1)
        margen = 1.96 * math.sqrt(varianza / len(diferencias))
        intervalo = [media - margen, media + margen]
    else:
        intervalo = None
    return {
        "brier_modelo_con_cuotas_pareadas": sum(errores_modelo) / len(pares),
        "brier_mercado_sin_margen": sum(errores_mercado) / len(pares),
        "diferencia_brier_modelo_menos_mercado": media,
        "intervalo_diferencia_brier_95_aproximado": intervalo,
    }


def _metricas_decision(casos: List[Tuple[bool, bool, float]]) -> Dict[str, object]:
    tp = sum(1 for recomendada, acierto, _ in casos if recomendada and acierto)
    fp = sum(1 for recomendada, acierto, _ in casos if recomendada and not acierto)
    tn = sum(1 for recomendada, acierto, _ in casos if not recomendada and not acierto)
    fn = sum(1 for recomendada, acierto, _ in casos if not recomendada and acierto)
    roi = [retorno for recomendada, _, retorno in casos if recomendada]
    media_roi = sum(roi) / len(roi) if roi else None
    if len(roi) >= 2:
        media = media_roi or 0.0
        varianza = sum((retorno - media) ** 2 for retorno in roi) / (len(roi) - 1)
        margen = 1.96 * math.sqrt(varianza / len(roi))
        intervalo_roi = [media - margen, media + margen]
    else:
        intervalo_roi = None
    intervalos = {
        "sensibilidad": _wilson(tp, tp + fn),
        "especificidad": _wilson(tn, tn + fp),
        "vpp": _wilson(tp, tp + fp),
        "vpn": _wilson(tn, tn + fn),
    }
    return {
        "n_picks_con_cuotas_reales": len(casos),
        "matriz": {"verdaderos_positivos": tp, "falsos_positivos": fp, "verdaderos_negativos": tn, "falsos_negativos": fn},
        "sensibilidad": tp / (tp + fn) if tp + fn else None,
        "especificidad": tn / (tn + fp) if tn + fp else None,
        "vpp": tp / (tp + fp) if tp + fp else None,
        "vpn": tn / (tn + fn) if tn + fn else None,
        "intervalos_95_aproximados": intervalos,
        "recomendaciones_evaluadas": len(roi),
        "roi_por_unidad": media_roi,
        "intervalo_roi_95_aproximado": intervalo_roi,
    }


def _wilson(aciertos: int, total: int) -> Optional[List[float]]:
    if total <= 0:
        return None
    z = 1.96
    proporcion = aciertos / total
    divisor = 1 + z * z / total
    centro = (proporcion + z * z / (2 * total)) / divisor
    margen = z * math.sqrt(proporcion * (1 - proporcion) / total + z * z / (4 * total * total)) / divisor
    return [max(0.0, centro - margen), min(1.0, centro + margen)]


def _datetime_utc(value: object) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _snapshot_temporalmente_valido(snapshot: Dict[str, object], partido: Dict[str, object]) -> bool:
    if snapshot.get("pre_partido") is not True:
        return False
    capturado = _datetime_utc(snapshot.get("capturado_en"))
    inicio = _datetime_utc(partido.get("fecha"))
    return bool(capturado and inicio and capturado < inicio)


def _probabilidad_valida(snapshot: Dict[str, object]) -> bool:
    try:
        probability = float(snapshot.get("probabilidad_modelo"))
    except (TypeError, ValueError):
        return False
    return 0 < probability < 1 and bool(snapshot.get("modelo_version"))


def resumir_evidencia(partidos: object) -> Dict[str, object]:
    """Evaluate immutable pre-match snapshots against official results only."""
    rows = partidos if isinstance(partidos, list) else []
    grupos: Dict[Tuple[str, str], Dict[str, object]] = {}
    ahora = datetime.now(timezone.utc)
    clasificacion = {
        "prospectivas_verificables": 0,
        "historicas_legacy": 0,
        "incompletas": 0,
        "pendientes_resultado_oficial": 0,
        "no_evaluables": 0,
        "evaluables_calibracion": 0,
        "evaluables_rendimiento_economico": 0,
    }
    for partido in rows:
        if not isinstance(partido, dict):
            continue
        liga = str(partido.get("liga") or partido.get("liga_api") or "Liga sin identificar")
        liga_id = str(partido.get("league_id") or "")
        clave_liga = "id:" + liga_id if liga_id else "nombre:" + liga.casefold()
        resultados = _resultado_oficial(partido.get("picks_valor"))
        historico = partido.get("predicciones") if isinstance(partido.get("predicciones"), list) else []
        snapshots_por_tipo: Dict[str, List[Dict[str, object]]] = {}
        snapshots_por_tipo_todos: Dict[str, List[Dict[str, object]]] = {}
        for snapshot in historico:
            if not isinstance(snapshot, dict):
                continue
            capturado = snapshot.get("capturado_en")
            for mercado in snapshot.get("mercados", []):
                if isinstance(mercado, dict):
                    entrada = {
                        **mercado, "capturado_en": capturado,
                        "modelo_version": snapshot.get("modelo_version"),
                        "tipo_captura": snapshot.get("tipo_captura"),
                        "pre_partido": snapshot.get("pre_partido"),
                        "snapshot_id": snapshot.get("snapshot_id"),
                    }
                    tipo_snapshot = str(mercado.get("tipo"))
                    snapshots_por_tipo_todos.setdefault(tipo_snapshot, []).append(entrada)
                    if _snapshot_temporalmente_valido(snapshot, partido):
                        snapshots_por_tipo.setdefault(tipo_snapshot, []).append(entrada)
        for tipo in MERCADOS_EVALUABLES:
            snapshots = snapshots_por_tipo.get(tipo, [])
            snapshots.sort(key=lambda snap: str(snap.get("capturado_en") or ""))
            cierres = [snap for snap in snapshots if snap.get("tipo_captura") == "cierre_prepartido_15m"]
            # Score the latest closing-window forecast once per fixture/market.
            # Early recommendations remain auditable but are not closing-price observations.
            snapshot_final = cierres[-1] if cierres else (snapshots[-1] if snapshots else None)
            picks = partido.get("picks_valor", [])
            pick_actual = next((p for p in picks if isinstance(p, dict) and p.get("tipo") == tipo), None) if isinstance(picks, list) else None
            version = str(
                (snapshot_final or {}).get("modelo_version")
                or (pick_actual or {}).get("modelo_version")
                or partido.get("modelo_version")
                or "historico_legacy"
            )
            clave = (clave_liga, tipo + ":" + version)
            grupo = grupos.setdefault(clave, {
                "liga": liga, "league_id": int(liga_id) if liga_id.isdigit() else None,
                "pais": str(partido.get("pais") or ""),
                "mercado": tipo, "version_modelo": version, "partidos_finalizados_oficiales": 0,
                "resultados_estimados_ignorados": 0, "pendientes_sin_resultado": 0,
                "capturas_cierre_prepartido_evaluadas": 0,
                "pronosticos_validacion": [], "pronosticos_legacy": 0,
                "pronosticos_pareados": [], "decisiones": [],
            })
            todos_tipo = snapshots_por_tipo_todos.get(tipo, [])
            if pick_actual and pick_actual.get("resultado_pick") in {"GANADO", "PERDIDO"}:
                if pick_actual.get("resultado_estimado") is True:
                    grupo["resultados_estimados_ignorados"] += 1
                elif tipo in resultados and snapshot_final and _probabilidad_valida(snapshot_final):
                    grupo["partidos_finalizados_oficiales"] += 1
                    if snapshot_final.get("tipo_captura") == "cierre_prepartido_15m":
                        grupo["capturas_cierre_prepartido_evaluadas"] += 1
                    prob = snapshot_final.get("probabilidad_modelo")
                    try:
                        prob = float(prob)
                        if 0 < prob < 1:
                            grupo["pronosticos_validacion"].append((prob, int(pick_actual["resultado_pick"] == "GANADO")))
                    except (TypeError, ValueError):
                        pass
                elif tipo in resultados:
                    grupo["pronosticos_legacy"] += 1
            elif any(
                _probabilidad_valida(snap)
                for snap in snapshots_por_tipo.get(tipo, [])
            ):
                grupo["pendientes_sin_resultado"] += 1
            # Classification is derived only. Source rows and snapshots are untouched.
            temporal = [snap for snap in snapshots_por_tipo.get(tipo, []) if _probabilidad_valida(snap)]
            if temporal:
                if tipo in resultados and pick_actual and pick_actual.get("resultado_estimado") is not True:
                    clasificacion["prospectivas_verificables"] += 1
                    clasificacion["evaluables_calibracion"] += 1
                elif pick_actual and pick_actual.get("resultado_estimado") is True:
                    clasificacion["no_evaluables"] += 1
                else:
                    clasificacion["pendientes_resultado_oficial"] += 1
            elif todos_tipo:
                if any(_snapshot_temporalmente_valido(
                    {
                        "pre_partido": item.get("pre_partido"),
                        "capturado_en": item.get("capturado_en"),
                    }, partido
                ) for item in todos_tipo):
                    clasificacion["incompletas"] += 1
                else:
                    clasificacion["no_evaluables"] += 1
            else:
                clasificacion["historicas_legacy"] += 1
            exactos = [
                snap for snap in cierres
                if snap.get("cuotas_reales_pareadas") is True and _probabilidad_valida(snap)
            ]
            if exactos and tipo in resultados:
                snap = exactos[-1]
                try:
                    p_model = float(snap.get("probabilidad_modelo"))
                    p_market = float(snap.get("probabilidad_mercado_sin_margen"))
                    cuota = float(snap.get("cuota_ofrecida"))
                    if not (0 < p_model < 1 and 0 < p_market < 1 and cuota > 1):
                        continue
                except (TypeError, ValueError):
                    continue
                pick = resultados[tipo]
                acierto = pick["resultado_pick"] == "GANADO"
                grupo["pronosticos_pareados"].append((p_model, p_market, int(acierto)))
                clasificacion["evaluables_rendimiento_economico"] += 1
                recomendada = snap.get("recomendacion") == "APUESTA"
                retorno = cuota - 1.0 if acierto else -1.0
                grupo["decisiones"].append((recomendada, acierto, retorno))
    salida = []
    for grupo in grupos.values():
        forecast = grupo.pop("pronosticos_validacion")
        paired = grupo.pop("pronosticos_pareados")
        decisions = grupo.pop("decisiones")
        oficiales = int(grupo["partidos_finalizados_oficiales"])
        grupo["brier_probabilidad_archivada"] = _brier(forecast)
        decisiones_metricas = _metricas_decision(decisions)
        n_apuesta = decisiones_metricas["n_picks_con_cuotas_reales"]
        limites_roi = decisiones_metricas["intervalo_roi_95_aproximado"]
        lower_roi_positive = bool(limites_roi and limites_roi[0] > 0)
        metricas_pareadas = _comparar_brier(paired)
        intervalo_brier = metricas_pareadas["intervalo_diferencia_brier_95_aproximado"]
        modelo_supera_mercado = bool(intervalo_brier and intervalo_brier[1] < 0)
        estado = "RECOPILANDO"
        motivo = "Faltan 30 liquidaciones oficiales para estimar la distribución del mercado."
        if oficiales >= MIN_MUESTRA_CONTEO:
            estado = "EN VALIDACIÓN"
            motivo = "Hay muestra para estimar el mercado, pero falta evidencia prospectiva con cuotas reales."
        if n_apuesta >= MIN_MUESTRA_PILOTO and lower_roi_positive and modelo_supera_mercado:
            estado = "REVISIÓN PARA PILOTO"
            motivo = "El ROI y la puntuación probabilística superan al mercado en la muestra; requiere revisión humana y no garantiza rentabilidad."
        grupo.update(decisiones_metricas)
        grupo.update(metricas_pareadas)
        grupo["estado_evidencia"] = estado
        grupo["motivo_estado"] = motivo
        grupo["es_suficiente_para_declarar_edge"] = False
        salida.append(grupo)
    salida.sort(key=lambda item: (item["liga"].casefold(), item["mercado"]))
    return {
        "generado_en": ahora.isoformat(),
        "politica": {
            "resultados_estimados_cuentan_como_oficiales": False,
            "legacy_incluido_en_metricas_prospectivas": False,
            "umbral_modelo_conteo": MIN_MUESTRA_CONTEO,
            "umbral_revision_piloto": MIN_MUESTRA_PILOTO,
            "declaracion_edge_confirmado": False,
            "nota": "Un umbral de muestra habilita evaluación, no prueba rentabilidad. El ROI requiere cuotas reales capturadas antes del partido.",
        },
        "clasificacion_observaciones": clasificacion,
        "mercados": salida,
    }
