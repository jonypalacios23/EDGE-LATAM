from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

if __package__:
    from .calibracion import INTEGRIDAD_VERSION
    from .modelos_probabilidad import MODELO_VERSION
else:
    from calibracion import INTEGRIDAD_VERSION
    from modelos_probabilidad import MODELO_VERSION

MERCADOS_EVALUABLES = (
    "corners_over_8_5",
    "goles_over_2_5",
    "tarjetas_over_4_5",
    "tiros_over_8_5",
    "doble_oportunidad_1x",
)
LINEAS_MERCADO = {
    "corners_over_8_5": 8.5,
    "goles_over_2_5": 2.5,
    "tarjetas_over_4_5": 4.5,
    "tiros_over_8_5": 8.5,
    "doble_oportunidad_1x": None,
}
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
        try:
            cuota_num = float(cuota) if cuota is not None else None
        except (TypeError, ValueError):
            cuota_num = None
        try:
            cuota_opuesta_num = float(cuota_raw.get("under"))
            cuota_num_para_mercado = float(cuota_raw.get("over"))
            if cuota_opuesta_num > 1 and cuota_num_para_mercado > 1:
                inv_over = 1.0 / cuota_num_para_mercado
                inv_under = 1.0 / cuota_opuesta_num
                prob_mercado_num = inv_over / (inv_over + inv_under)
            else:
                prob_mercado_num = None
        except (TypeError, ValueError):
            prob_mercado_num = None
        # Some 1X snapshots expose a no-vig probability derived from the three
        # 1X2 outcomes. Preserve it as market reference, but do not mark the
        # economic comparison evaluable without exact market/period/rule proof.
        if prob_mercado_num is None:
            try:
                fair_probability = float(cuota_raw.get("probabilidad_sin_margen"))
                if 0 < fair_probability < 1:
                    prob_mercado_num = fair_probability
            except (TypeError, ValueError):
                pass
        cuota_real_pareada = (
            cuota_num is not None and cuota_num > 1
            and prob_mercado_num is not None and 0 < prob_mercado_num < 1
            and pick.get("comparacion_economica") == "EVALUABLE"
            and pick.get("identidad_mercado_verificada") is True
            and pick.get("cuota_estimada") is False
        )
        mercados.append({
            "tipo": tipo,
            "linea": pick.get("linea"),
            "probabilidad_modelo": pick.get("probabilidad_real", pick.get("probabilidad_base")),
            "probabilidad_base": pick.get("probabilidad_base"),
            "probabilidad_mercado_sin_margen": prob_mercado_num,
            "probabilidad_equilibrio_cuota": (1.0 / cuota_num) if cuota_num is not None and cuota_num > 1 else None,
            "cuota_ofrecida": cuota_num,
            "cuota_opuesta": cuota_raw.get("under"),
            "fuente_cuotas": cuota_raw.get("source"),
            "bookmaker_id": cuota_raw.get("bookmaker_id"),
            "bookmaker_name": cuota_raw.get("bookmaker_name"),
            "periodo": cuota_raw.get("periodo"),
            "mercado_id": cuota_raw.get("mercado_id"),
            "capturada_en": cuota_raw.get("capturada_en"),
            "reglas_liquidacion_verificadas": cuota_raw.get("reglas_liquidacion_verificadas") is True,
            "captura_cuota_en": cuota_raw.get("capturada_en"),
            "fixture_id": partido.get("fixture_id"),
            "resultado_disponible_en": None,
            "cuotas_reales_pareadas": bool(cuota_real_pareada),
            "edge": pick.get("edge"),
            "edge_mercado_sin_margen": pick.get("edge_mercado_sin_margen"),
            "edge_probabilidad_equilibrio": pick.get("edge_probabilidad_equilibrio"),
            "valor_esperado_teorico": pick.get("valor_esperado_teorico"),
            "recomendacion": "APUESTA" if pick.get("tiene_valor") else "NO_APUESTA",
            "comparacion_estimada": bool(pick.get("comparacion_estimada", True)),
            "comparacion_economica": "EVALUABLE" if cuota_real_pareada else "NO_EVALUABLE",
            "motivo_no_evaluable": None if cuota_real_pareada else (pick.get("motivo_no_evaluable") or "Faltan datos verificables de cuota pareada y mercado exacto."),
        })
    mercados.sort(key=lambda mercado: mercado["tipo"])
    modelos_sombra = []
    for modelo in partido.get("modelos_sombra", []) if isinstance(partido.get("modelos_sombra"), list) else []:
        if not isinstance(modelo, dict) or modelo.get("shadow_only") is not True:
            continue
        if str(modelo.get("market")) != "goles_over_2_5":
            continue
        try:
            linea_sombra = float(modelo.get("line"))
            probabilidad_sombra = float(modelo.get("probability"))
        except (TypeError, ValueError):
            continue
        if abs(linea_sombra - 2.5) > 1e-9 or not 0 < probabilidad_sombra < 1:
            continue
        modelos_sombra.append({
            "model_id": str(modelo.get("model_id") or ""),
            "model_version": str(modelo.get("model_version") or ""),
            "market": "goles_over_2_5",
            "line": 2.5,
            "probability": probabilidad_sombra,
            "lambda_home": modelo.get("lambda_home"),
            "lambda_away": modelo.get("lambda_away"),
            "half_life_days": modelo.get("half_life_days"),
            "prior_strength": modelo.get("prior_strength"),
            "league_history_n": modelo.get("league_history_n"),
            "home_venue_history_n": modelo.get("home_venue_history_n"),
            "away_venue_history_n": modelo.get("away_venue_history_n"),
            "latest_training_kickoff_utc": modelo.get("latest_training_kickoff_utc"),
            "cutoff_utc": modelo.get("cutoff_utc"),
            "shadow_only": True,
        })
    modelos_sombra.sort(key=lambda model: (model["model_id"], model["model_version"]))
    version = str(partido.get("modelo_version") or MODELO_VERSION)
    fuente = {
        "fixture_id": partido.get("fixture_id"),
        "modelo_version": version,
        "integridad_version": INTEGRIDAD_VERSION,
        "pre_partido": pre_partido,
        "tipo_captura": tipo_captura,
        "mercados": mercados,
        "modelos_sombra": modelos_sombra,
    }
    serializado = json.dumps(fuente, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    huella = hashlib.sha256(serializado.encode("utf-8")).hexdigest()
    return {
        "snapshot_id": huella,
        "prediccion_id": huella,
        "fixture_id": partido.get("fixture_id"),
        "capturado_en": capturado.isoformat(),
        "modelo_version": version,
        "integridad_version": INTEGRIDAD_VERSION,
        "pre_partido": pre_partido,
        "tipo_captura": tipo_captura,
        "minutos_antes_inicio": round(minutos_antes_inicio, 1) if minutos_antes_inicio is not None else None,
        "mercados": mercados,
        "modelos_sombra": modelos_sombra,
    }


def _resultado_oficial(picks: object) -> Dict[str, Dict[str, object]]:
    salida = {}
    if not isinstance(picks, list):
        return salida
    for pick in picks:
        if not isinstance(pick, dict):
            continue
        tipo = str(pick.get("tipo"))
        expected_line = LINEAS_MERCADO.get(tipo, "__unsupported__")
        try:
            exact_line = (pick.get("linea") is None and expected_line is None) or abs(float(pick.get("linea")) - float(expected_line)) <= 1e-9
        except (TypeError, ValueError):
            exact_line = False
        if (
            exact_line
            and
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


def _log_loss(pares: List[Tuple[float, int]]) -> Optional[float]:
    if not pares:
        return None
    epsilon = 1e-15
    return -sum(
        acierto * math.log(min(1 - epsilon, max(epsilon, probabilidad)))
        + (1 - acierto) * math.log(min(1 - epsilon, max(epsilon, 1 - probabilidad)))
        for probabilidad, acierto in pares
    ) / len(pares)


def _misma_linea(a: object, b: object) -> bool:
    try:
        return abs(float(a) - float(b)) <= 1e-9
    except (TypeError, ValueError):
        return False


def _intervalo_bloques_99(diferencias: List[float], fechas: Optional[List[Optional[str]]], semilla: int):
    bloques: Dict[str, List[float]] = {}
    for index, diferencia in enumerate(diferencias):
        fecha = fechas[index] if fechas and index < len(fechas) else None
        if fecha:
            bloques.setdefault(str(fecha), []).append(diferencia)
    if len(diferencias) < 30 or len(bloques) < 10:
        return None, "Insuficiente: se requieren al menos 30 pares y 10 fechas distintas para IC temporal 99% ajustado por cinco mercados."
    rng = random.Random(semilla)
    keys = sorted(bloques)
    medias = []
    for _ in range(3000):
        seleccion = [rng.choice(keys) for _ in keys]
        muestra = [value for key in seleccion for value in bloques[key]]
        if muestra:
            medias.append(sum(muestra) / len(muestra))
    medias.sort()
    return [medias[int(.005 * (len(medias) - 1))], medias[int(.995 * (len(medias) - 1))]], "Bootstrap por fecha del partido; IC 99% Bonferroni para cinco mercados."


def _comparar_brier(
    pares: List[Tuple[float, float, int]],
    fechas: Optional[List[Optional[str]]] = None,
    semilla: int = 1729,
) -> Dict[str, object]:
    if not pares:
        return {
            "brier_modelo_con_cuotas_pareadas": None,
            "brier_mercado_sin_margen": None,
            "diferencia_brier_modelo_menos_mercado": None,
            "intervalo_diferencia_brier_95_aproximado": None,
            "intervalo_diferencia_brier_99_bloques_temporales": None,
            "metodo_intervalo_brier": "No estimable: no hay observaciones pareadas.",
            "log_loss_modelo": None,
            "log_loss_mercado_sin_margen": None,
            "diferencia_log_loss_modelo_menos_mercado": None,
            "intervalo_diferencia_log_loss_99_bloques_temporales": None,
        }
    errores_modelo = [(p_modelo - resultado) ** 2 for p_modelo, _, resultado in pares]
    errores_mercado = [(p_mercado - resultado) ** 2 for _, p_mercado, resultado in pares]
    diferencias = [modelo - mercado for modelo, mercado in zip(errores_modelo, errores_mercado)]
    pares_resultado = [(p_modelo, resultado) for p_modelo, _, resultado in pares]
    pares_mercado = [(p_mercado, resultado) for _, p_mercado, resultado in pares]
    errores_log_modelo = [
        -resultado * math.log(max(1e-15, min(1 - 1e-15, p_modelo)))
        -(1 - resultado) * math.log(max(1e-15, min(1 - 1e-15, 1 - p_modelo)))
        for p_modelo, _, resultado in pares
    ]
    errores_log_mercado = [
        -resultado * math.log(max(1e-15, min(1 - 1e-15, p_mercado)))
        -(1 - resultado) * math.log(max(1e-15, min(1 - 1e-15, 1 - p_mercado)))
        for _, p_mercado, resultado in pares
    ]
    diferencias_log = [modelo - mercado for modelo, mercado in zip(errores_log_modelo, errores_log_mercado)]
    media = sum(diferencias) / len(diferencias)
    if len(diferencias) > 1:
        varianza = sum((valor - media) ** 2 for valor in diferencias) / (len(diferencias) - 1)
        margen = 1.96 * math.sqrt(varianza / len(diferencias))
        intervalo = [media - margen, media + margen]
    else:
        intervalo = None
    intervalo_bloques, metodo = _intervalo_bloques_99(diferencias, fechas, semilla)
    intervalo_log, _ = _intervalo_bloques_99(diferencias_log, fechas, semilla + 1)
    return {
        "brier_modelo_con_cuotas_pareadas": sum(errores_modelo) / len(pares),
        "brier_mercado_sin_margen": sum(errores_mercado) / len(pares),
        "diferencia_brier_modelo_menos_mercado": media,
        "intervalo_diferencia_brier_95_aproximado": intervalo,
        "intervalo_diferencia_brier_99_bloques_temporales": intervalo_bloques,
        "metodo_intervalo_brier": metodo,
        "log_loss_modelo": _log_loss(pares_resultado),
        "log_loss_mercado_sin_margen": _log_loss(pares_mercado),
        "diferencia_log_loss_modelo_menos_mercado": sum(diferencias_log) / len(diferencias_log),
        "intervalo_diferencia_log_loss_99_bloques_temporales": intervalo_log,
    }


def _metricas_decision(
    casos: List[Tuple[bool, bool, float]], fechas: Optional[List[Optional[str]]] = None
) -> Dict[str, object]:
    tp = sum(1 for recomendada, acierto, _ in casos if recomendada and acierto)
    fp = sum(1 for recomendada, acierto, _ in casos if recomendada and not acierto)
    tn = sum(1 for recomendada, acierto, _ in casos if not recomendada and not acierto)
    fn = sum(1 for recomendada, acierto, _ in casos if not recomendada and acierto)
    roi = [retorno for recomendada, _, retorno in casos if recomendada]
    media_roi = sum(roi) / len(roi) if roi else None
    bloques_roi: Dict[str, List[float]] = {}
    if fechas:
        for index, caso in enumerate(casos):
            if not caso[0]:
                continue
            fecha = fechas[index] if index < len(fechas) else None
            if fecha:
                bloques_roi.setdefault(str(fecha), []).append(caso[2])
    intervalo_roi = None
    metodo_roi = "Insuficiente: se requieren al menos 30 decisiones y 10 fechas para IC temporal 99% ajustado por cinco mercados."
    if len(roi) >= 30 and len(bloques_roi) >= 10:
        rng = random.Random(2731)
        keys = sorted(bloques_roi)
        replicas = []
        for _ in range(3000):
            selected = [rng.choice(keys) for _ in keys]
            values = [value for key in selected for value in bloques_roi[key]]
            if values:
                replicas.append(sum(values) / len(values))
        replicas.sort()
        intervalo_roi = [replicas[int(.005 * (len(replicas) - 1))], replicas[int(.995 * (len(replicas) - 1))]]
        metodo_roi = "Bootstrap por fecha del partido; IC 99% Bonferroni para cinco mercados."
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
        "intervalo_roi_95_aproximado": None,
        "intervalo_roi_99_bloques_temporales": intervalo_roi,
        "metodo_intervalo_roi": metodo_roi,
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
    if snapshot.get("fixture_id") is not None and str(snapshot.get("fixture_id")) != str(partido.get("fixture_id")):
        return False
    capturado = _datetime_utc(snapshot.get("capturado_en"))
    inicio = _datetime_utc(partido.get("fecha"))
    return bool(capturado and inicio and capturado < inicio)


def _probabilidad_valida(snapshot: Dict[str, object]) -> bool:
    try:
        probability = float(snapshot.get("probabilidad_base", snapshot.get("probabilidad_modelo")))
    except (TypeError, ValueError):
        return False
    return 0 < probability < 1 and bool(snapshot.get("modelo_version"))


def resumir_evidencia(partidos: object) -> Dict[str, object]:
    """Evaluate immutable pre-match snapshots against official results only."""
    rows = partidos if isinstance(partidos, list) else []
    grupos: Dict[Tuple[str, str, str], Dict[str, object]] = {}
    grupos_sombra: Dict[Tuple[str, str, str, str], Dict[str, object]] = {}
    ahora = datetime.now(timezone.utc)
    clasificacion = {
        "partidos_analizados": len({str(p.get("fixture_id") or id(p)) for p in rows if isinstance(p, dict)}),
        "mercados_analizados": 0,
        "senales_favorables": 0,
        "senales_no_favorables": 0,
        "predicciones_prospectivas_verificables": 0,
        "predicciones_legacy": 0,
        "resultados_oficiales": 0,
        "resultados_estimados": 0,
        "resultados_pendientes": 0,
        "observaciones_economicamente_evaluables": 0,
        "prospectivas_verificables": 0,
        "historicas_legacy": 0,
        "incompletas": 0,
        "pendientes_resultado_oficial": 0,
        "no_evaluables": 0,
        "evaluables_calibracion": 0,
        "evaluables_rendimiento_economico": 0,
    }
    seen_result_ids = set()
    for partido in rows:
        if not isinstance(partido, dict):
            continue
        liga = str(partido.get("liga") or partido.get("liga_api") or "Liga sin identificar")
        liga_id = str(partido.get("league_id") or "")
        pais = str(partido.get("pais") or "").strip().casefold()
        clave_liga = "id:" + liga_id if liga_id else "pais:" + pais + "|liga:" + liga.casefold()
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
                        "integridad_version": snapshot.get("integridad_version"),
                        "tipo_captura": snapshot.get("tipo_captura"),
                        "pre_partido": snapshot.get("pre_partido"),
                        "snapshot_id": snapshot.get("snapshot_id"),
                    }
                    tipo_snapshot = str(mercado.get("tipo"))
                    snapshots_por_tipo_todos.setdefault(tipo_snapshot, []).append(entrada)
                    if _snapshot_temporalmente_valido(snapshot, partido):
                        snapshots_por_tipo.setdefault(tipo_snapshot, []).append(entrada)
        for tipo in MERCADOS_EVALUABLES:
            clasificacion["mercados_analizados"] += 1
            snapshots = snapshots_por_tipo.get(tipo, [])
            snapshots.sort(key=lambda snap: str(snap.get("capturado_en") or ""))
            cierres = [snap for snap in snapshots if snap.get("tipo_captura") == "cierre_prepartido_15m"]
            # Score the latest closing-window forecast once per fixture/market.
            # Early recommendations remain auditable but are not closing-price observations.
            snapshot_final = cierres[-1] if cierres else (snapshots[-1] if snapshots else None)
            picks = partido.get("picks_valor", [])
            pick_actual = None
            if isinstance(picks, list):
                for candidate in picks:
                    if not isinstance(candidate, dict) or candidate.get("tipo") != tipo:
                        continue
                    expected_line = LINEAS_MERCADO[tipo]
                    try:
                        line_ok = (candidate.get("linea") is None and expected_line is None) or abs(float(candidate.get("linea")) - float(expected_line)) <= 1e-9
                    except (TypeError, ValueError):
                        line_ok = False
                    if line_ok:
                        pick_actual = candidate
                        break
            if pick_actual is not None:
                if pick_actual.get("tiene_valor") is True:
                    clasificacion["senales_favorables"] += 1
                else:
                    clasificacion["senales_no_favorables"] += 1
                if pick_actual.get("resultado_estimado") is True and pick_actual.get("resultado_pick") in {"GANADO", "PERDIDO"}:
                    clasificacion["resultados_estimados"] += 1
                elif pick_actual.get("resultado_pick") in {"GANADO", "PERDIDO"} and pick_actual.get("resultado_estimado") is False and pick_actual.get("resultado_fuente") in {"API-Football", "API Football"}:
                    result_key = (str(partido.get("fixture_id") or ""), tipo)
                    if result_key not in seen_result_ids:
                        clasificacion["resultados_oficiales"] += 1
                        seen_result_ids.add(result_key)
                elif pick_actual.get("resultado_pick") in {None, "PENDIENTE"}:
                    clasificacion["resultados_pendientes"] += 1
            version = str(
                (snapshot_final or {}).get("modelo_version")
                or (pick_actual or {}).get("modelo_version")
                or partido.get("modelo_version")
                or "historico_legacy"
            )
            integridad_version = str(
                (snapshot_final or {}).get("integridad_version")
                or (pick_actual or {}).get("integridad_version")
                or partido.get("integridad_version")
                or "sin_version_integridad"
            )
            clave = (clave_liga, tipo + ":" + version, integridad_version)
            grupo = grupos.setdefault(clave, {
                "liga": liga, "league_id": int(liga_id) if liga_id.isdigit() else None,
                "pais": str(partido.get("pais") or ""),
                "mercado": tipo, "version_modelo": version,
                "integridad_version": integridad_version,
                "partidos_finalizados_oficiales": 0,
                "resultados_estimados_ignorados": 0, "pendientes_sin_resultado": 0,
                "capturas_cierre_prepartido_evaluadas": 0,
                "pronosticos_validacion": [], "pronosticos_legacy": 0,
                "pronosticos_pareados": [], "fechas_pareadas": [], "decisiones": [],
            })
            todos_tipo = snapshots_por_tipo_todos.get(tipo, [])
            if pick_actual and pick_actual.get("resultado_pick") in {"GANADO", "PERDIDO"}:
                if pick_actual.get("resultado_estimado") is True:
                    grupo["resultados_estimados_ignorados"] += 1
                elif tipo in resultados and snapshot_final and _probabilidad_valida(snapshot_final):
                    grupo["partidos_finalizados_oficiales"] += 1
                    if snapshot_final.get("tipo_captura") == "cierre_prepartido_15m":
                        grupo["capturas_cierre_prepartido_evaluadas"] += 1
                    prob = snapshot_final.get("probabilidad_base", snapshot_final.get("probabilidad_modelo"))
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
                    clasificacion["predicciones_prospectivas_verificables"] += 1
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
                clasificacion["predicciones_legacy"] += 1
            exactos = [
                snap for snap in cierres
                if snap.get("cuotas_reales_pareadas") is True and _probabilidad_valida(snap)
            ]
            if exactos and tipo in resultados:
                snap = exactos[-1]
                # Require the same fixture, exact market/line, 90-minute period,
                # identified bookmaker and verified settlement rules.
                linea_esperada = {
                    "corners_over_8_5": 8.5, "goles_over_2_5": 2.5,
                    "tarjetas_over_4_5": 4.5, "tiros_over_8_5": 8.5,
                    "doble_oportunidad_1x": None,
                }[tipo]
                try:
                    linea_ok = (snap.get("linea") is None and linea_esperada is None) or abs(float(snap.get("linea")) - float(linea_esperada)) <= 1e-9
                except (TypeError, ValueError):
                    linea_ok = False
                captura_cuota = _datetime_utc(snap.get("captura_cuota_en"))
                captura_forecast = _datetime_utc(snap.get("capturado_en"))
                if not (
                    str(snap.get("fixture_id")) == str(partido.get("fixture_id"))
                    and snap.get("tipo") == tipo
                    and linea_ok
                    and snap.get("periodo") == "reglamentario_90m"
                    and bool(snap.get("bookmaker_id") or snap.get("bookmaker_name"))
                    and snap.get("reglas_liquidacion_verificadas") is True
                    and captura_cuota is not None
                    and captura_forecast is not None
                    and captura_cuota <= captura_forecast
                ):
                    continue
                try:
                    p_model = float(snap.get("probabilidad_base", snap.get("probabilidad_modelo")))
                    p_market = float(snap.get("probabilidad_mercado_sin_margen"))
                    cuota = float(snap.get("cuota_ofrecida"))
                    if not (0 < p_model < 1 and 0 < p_market < 1 and cuota > 1):
                        continue
                except (TypeError, ValueError):
                    continue
                pick = resultados[tipo]
                acierto = pick["resultado_pick"] == "GANADO"
                grupo["pronosticos_pareados"].append((p_model, p_market, int(acierto)))
                grupo["fechas_pareadas"].append(str(partido.get("fecha_local") or partido.get("fecha") or "")[:10])
                clasificacion["evaluables_rendimiento_economico"] += 1
                clasificacion["observaciones_economicamente_evaluables"] += 1
                recomendada = snap.get("recomendacion") == "APUESTA"
                retorno = cuota - 1.0 if acierto else -1.0
                grupo["decisiones"].append((recomendada, acierto, retorno))
        # Experimental shadow probabilities are evaluated in a separate bucket.
        # They never enter V1 signal counts, calibration, or economic metrics.
        snapshots_sombra = [snap for snap in historico if isinstance(snap, dict) and _snapshot_temporalmente_valido(snap, partido)]
        snapshots_sombra.sort(key=lambda snap: str(snap.get("capturado_en") or ""))
        cierres_sombra = [snap for snap in snapshots_sombra if snap.get("tipo_captura") == "cierre_prepartido_15m"]
        snapshot_sombra = cierres_sombra[-1] if cierres_sombra else (snapshots_sombra[-1] if snapshots_sombra else None)
        if snapshot_sombra:
            sombra_outcome = resultados.get("goles_over_2_5")
            for sombra in snapshot_sombra.get("modelos_sombra", []) if isinstance(snapshot_sombra.get("modelos_sombra"), list) else []:
                if not isinstance(sombra, dict) or sombra.get("shadow_only") is not True:
                    continue
                if sombra.get("market") != "goles_over_2_5" or not _misma_linea(sombra.get("line"), 2.5):
                    continue
                try:
                    p_sombra = float(sombra.get("probability"))
                except (TypeError, ValueError):
                    continue
                if not 0 < p_sombra < 1 or not sombra.get("model_id") or not sombra.get("model_version"):
                    continue
                clave_sombra = (clave_liga, str(sombra["model_id"]), str(sombra["model_version"]), str(snapshot_sombra.get("integridad_version") or "sin_version_integridad"))
                grupo_sombra = grupos_sombra.setdefault(clave_sombra, {
                    "liga": liga,
                    "league_id": int(liga_id) if liga_id.isdigit() else None,
                    "pais": str(partido.get("pais") or ""),
                    "model_id": str(sombra["model_id"]),
                    "model_version": str(sombra["model_version"]),
                    "mercado": "goles_over_2_5",
                    "linea": 2.5,
                    "integridad_version": str(snapshot_sombra.get("integridad_version") or "sin_version_integridad"),
                    "predicciones_capturadas": 0,
                    "predicciones_temporalmente_validas": 0,
                    "resultados_oficiales_evaluables": 0,
                    "resultados_pendientes": 0,
                    "pares": [],
                    "capturas_cierre_prepartido": 0,
                })
                grupo_sombra["predicciones_capturadas"] += 1
                grupo_sombra["predicciones_temporalmente_validas"] += 1
                if snapshot_sombra.get("tipo_captura") == "cierre_prepartido_15m":
                    grupo_sombra["capturas_cierre_prepartido"] += 1
                if sombra_outcome is None:
                    grupo_sombra["resultados_pendientes"] += 1
                else:
                    grupo_sombra["resultados_oficiales_evaluables"] += 1
                    grupo_sombra["pares"].append((p_sombra, int(sombra_outcome.get("resultado_pick") == "GANADO")))
    salida = []
    for grupo in grupos.values():
        forecast = grupo.pop("pronosticos_validacion")
        paired = grupo.pop("pronosticos_pareados")
        paired_dates = grupo.pop("fechas_pareadas")
        decisions = grupo.pop("decisiones")
        oficiales = int(grupo["partidos_finalizados_oficiales"])
        grupo["brier_probabilidad_archivada"] = _brier(forecast)
        grupo["log_loss_probabilidad_archivada"] = _log_loss(forecast)
        decisiones_metricas = _metricas_decision(decisions, paired_dates)
        n_apuesta = decisiones_metricas["n_picks_con_cuotas_reales"]
        limites_roi = decisiones_metricas["intervalo_roi_95_aproximado"]
        lower_roi_positive = bool(limites_roi and limites_roi[0] > 0)
        metricas_pareadas = _comparar_brier(paired, paired_dates)
        intervalo_brier = metricas_pareadas["intervalo_diferencia_brier_99_bloques_temporales"]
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
    salida_sombra = []
    for grupo_sombra in grupos_sombra.values():
        pares = grupo_sombra.pop("pares")
        grupo_sombra["brier_shadow"] = _brier(pares)
        grupo_sombra["log_loss_shadow"] = _log_loss(pares)
        grupo_sombra["sesgo_probabilidad_menos_frecuencia"] = (
            sum(probabilidad for probabilidad, _ in pares) / len(pares)
            - sum(resultado for _, resultado in pares) / len(pares)
            if pares else None
        )
        grupo_sombra["estado"] = "RECOPILANDO" if len(pares) < MIN_MUESTRA_CONTEO else "EVALUACION_SOMBRA_RETROSPECTIVA"
        grupo_sombra["nota"] = "Candidato experimental separado de V1; no emite señales ni se usa para calibración o valor económico."
        salida_sombra.append(grupo_sombra)
    salida_sombra.sort(key=lambda item: (item["liga"].casefold(), item["model_id"]))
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
        "modelos_sombra": salida_sombra,
    }
