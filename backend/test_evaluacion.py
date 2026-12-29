from __future__ import annotations

import os
import json
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack
from unittest.mock import patch

from evaluacion import crear_snapshot, resumir_evidencia


def _partido_fixture(resultado, resultado_estimado=False, recomendacion=True):
    ahora = datetime.now(timezone.utc)
    inicio = ahora - timedelta(hours=3)
    kickoff = inicio.isoformat()
    pick = {
        "tipo": "corners_over_8_5",
        "linea": 8.5,
        "mercado": "Over 8.5 córners",
        "probabilidad_base": 0.62,
        "probabilidad_real": 0.62,
        "probabilidad_implicita": 0.52,
        "edge": 0.10,
        "cuota": 1.92,
        "cuota_estimada": False,
        "comparacion_estimada": False,
        "comparacion_economica": "EVALUABLE",
        "identidad_mercado_verificada": True,
        "tiene_valor": recomendacion,
        "modelo_version": "test-v1",
        "resultado_pick": resultado,
        "resultado_estimado": resultado_estimado,
        "resultado_fuente": "API-Football",
        "total_real": 11 if resultado == "GANADO" else 7,
    }
    partido = {
        "fixture_id": 9001 if resultado == "GANADO" else 9002,
        "liga": "Primera A", "league_id": 239,
        "fecha": kickoff, "es_finalizado": True,
        "modelo_version": "test-v1",
        "odds": {
            "corners_over_8_5": {
                "over": 1.92, "under": 1.80,
                "probabilidad_sin_margen": 0.52,
                "source": "provider",
                "bookmaker_id": 10, "bookmaker_name": "Casa de prueba",
                "mercado_id": "corners_over_8_5", "linea": 8.5,
                "periodo": "reglamentario_90m", "reglas_liquidacion_verificadas": True,
                "capturada_en": (inicio - timedelta(hours=1)).isoformat(),
            },
        },
        "picks_valor": [pick],
    }
    return partido


def test_snapshot_identifica_precios_pareados_y_estado_prepartido():
    partido = _partido_fixture("PENDIENTE")
    partido["fecha"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    snapshot = crear_snapshot(partido)
    assert snapshot["pre_partido"] is True
    mercado = snapshot["mercados"][0]
    assert mercado["cuotas_reales_pareadas"] is True
    assert mercado["cuota_ofrecida"] == 1.92
    p_over = 1 / 1.92
    p_under = 1 / 1.80
    assert abs(mercado["probabilidad_mercado_sin_margen"] - p_over / (p_over + p_under)) < 1e-12
    assert snapshot["modelo_version"] == "test-v1"
    assert snapshot["integridad_version"] == "edge-latam-integridad-b1.1"
    assert snapshot["fixture_id"] == partido["fixture_id"]


def test_snapshot_probabilistico_se_conserva_sin_cuota_real():
    partido = _partido_fixture("PENDIENTE")
    partido["fecha"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    partido.pop("odds", None)
    snapshot = crear_snapshot(partido)
    mercado = snapshot["mercados"][0]
    assert mercado["probabilidad_base"] == .62
    assert mercado["cuotas_reales_pareadas"] is False
    assert mercado["comparacion_economica"] == "NO_EVALUABLE"


def test_snapshot_conserva_probabilidad_no_vig_1x_sin_declarar_evaluabilidad_economica():
    partido = _partido_fixture("PENDIENTE")
    partido["picks_valor"] = [{
        "tipo": "doble_oportunidad_1x", "linea": None,
        "probabilidad_base": .72, "probabilidad_real": .72,
        "cuota": 1.30, "tiene_valor": False,
        "comparacion_economica": "NO_EVALUABLE", "cuota_estimada": False,
    }]
    partido["odds"] = {"doble_oportunidad_1x": {
        "over": 1.30, "probabilidad_sin_margen": .69,
        "source": "Bookkeeper", "bookmaker_id": 7,
        "capturada_en": datetime.now(timezone.utc).isoformat(),
        "mercado_id": "doble_oportunidad_1x", "periodo": None,
        "reglas_liquidacion_verificadas": False,
    }}
    snapshot = crear_snapshot(partido)
    market = snapshot["mercados"][0]
    assert market["probabilidad_mercado_sin_margen"] == .69
    assert market["cuotas_reales_pareadas"] is False
    assert market["comparacion_economica"] == "NO_EVALUABLE"


def test_metricas_decision_excluyen_estimados_y_son_por_mercado():
    ganado = _partido_fixture("GANADO", recomendacion=True)
    perdido = _partido_fixture("PERDIDO", recomendacion=False)
    estimado = _partido_fixture("GANADO", resultado_estimado=True)
    estimado["fixture_id"] = 9003
    for partido in (ganado, perdido, estimado):
        snapshot = crear_snapshot(partido)
        # Simulate a verifiable capture before the recorded kickoff.
        inicio = datetime.fromisoformat(partido["fecha"])
        snapshot["capturado_en"] = (inicio - timedelta(hours=1)).isoformat()
        snapshot["pre_partido"] = True
        snapshot["tipo_captura"] = "cierre_prepartido_15m"
        partido["predicciones"] = [snapshot]
    data = resumir_evidencia([ganado, perdido, estimado])
    mercado = next(item for item in data["mercados"] if item["mercado"] == "corners_over_8_5")
    assert mercado["partidos_finalizados_oficiales"] == 2
    assert mercado["resultados_estimados_ignorados"] == 1
    assert mercado["n_picks_con_cuotas_reales"] == 2
    assert mercado["log_loss_probabilidad_archivada"] is not None
    assert mercado["log_loss_modelo"] is not None
    assert mercado["intervalo_diferencia_brier_99_bloques_temporales"] is None
    assert "Insuficiente" in mercado["metodo_intervalo_brier"]
    assert mercado["matriz"] == {
        "verdaderos_positivos": 1, "falsos_positivos": 0,
        "verdaderos_negativos": 1, "falsos_negativos": 0,
    }
    assert mercado["sensibilidad"] == 1
    assert mercado["especificidad"] == 1
    assert mercado["vpp"] == 1
    assert mercado["vpn"] == 1
    assert mercado["estado_evidencia"] == "RECOPILANDO"


def test_legacy_no_se_mezcla_en_metricas_prospectivas_y_no_se_muta():
    legacy = _partido_fixture("GANADO")
    antes = json.dumps(legacy, sort_keys=True)
    data = resumir_evidencia([legacy])
    mercado = next(item for item in data["mercados"] if item["mercado"] == "corners_over_8_5")
    assert mercado["partidos_finalizados_oficiales"] == 0
    assert mercado["pronosticos_legacy"] == 1
    assert mercado["brier_probabilidad_archivada"] is None
    assert data["clasificacion_observaciones"]["historicas_legacy"] == 5
    assert json.dumps(legacy, sort_keys=True) == antes


def test_snapshot_posterior_al_inicio_no_se_evalua():
    partido = _partido_fixture("GANADO")
    snapshot = crear_snapshot(partido)
    snapshot["capturado_en"] = datetime.now(timezone.utc).isoformat()
    snapshot["pre_partido"] = True
    partido["predicciones"] = [snapshot]
    data = resumir_evidencia([partido])
    mercado = next(item for item in data["mercados"] if item["mercado"] == "corners_over_8_5")
    assert mercado["partidos_finalizados_oficiales"] == 0
    assert mercado["brier_probabilidad_archivada"] is None
    assert data["clasificacion_observaciones"]["no_evaluables"] == 5


def test_admin_endpoint_requires_configured_secret_and_valid_header():
    import main

    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"EDGE_ADMIN_TOKEN": "test-secret"}))
        stack.enter_context(patch("main.read_history", return_value=({"partidos": []}, None)))
        stack.enter_context(patch("main._blob_configured", return_value=False))
        result = main.obtener_metricas_admin("test-secret")
        assert result["datos_historicos"] == 0
        assert result["persistencia"] == "archivo_local"
        try:
            main.obtener_metricas_admin("wrong")
        except Exception as error:
            assert getattr(error, "status_code", None) == 403
        else:
            raise AssertionError("El token inválido fue aceptado")


def test_historico_guarda_snapshot_sin_escribirlo_de_nuevo_si_no_cambia():
    import main

    partido = _partido_fixture("PENDIENTE")
    partido["es_finalizado"] = False
    partido["estado"] = "NS"
    partido["fecha"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    with tempfile.TemporaryDirectory() as directorio:
        ruta = os.path.join(directorio, "hist.json")
        with patch.dict(os.environ, {"EDGE_HISTORY_FILE": ruta}):
            main._guardar_historico([partido])
            primero = json.loads(Path(ruta).read_text(encoding="utf-8"))["partidos"][0]
            actualizado = primero["actualizado_en"]
            assert len(primero["predicciones"]) == 1
            assert primero["predicciones"][0]["pre_partido"] is True
            main._guardar_historico([partido])
            segundo = json.loads(Path(ruta).read_text(encoding="utf-8"))["partidos"][0]
            assert len(segundo["predicciones"]) == 1
            assert segundo["actualizado_en"] == actualizado


def test_endpoint_publico_no_expone_snapshots_internos():
    import main

    partido = _partido_fixture("GANADO")
    partido["es_finalizado"] = True
    partido["fecha_local"] = datetime.now(timezone.utc).date().isoformat()
    partido["marcador_final"] = "2-1"
    partido["predicciones"] = [{"snapshot_id": "confidencial"}]
    with patch("main.read_history", return_value=({"partidos": [partido]}, None)), \
         patch("main.partido_en_liga_habilitada", return_value=True):
        respuesta = main.obtener_historico()
    publico = respuesta["partidos"][0]
    assert "predicciones" not in publico
    assert "odds" not in publico


def test_resumen_historico_identifica_global_legacy_prospectivo_pendiente_y_sin_fuente():
    import main

    legacy = _partido_fixture("GANADO")
    legacy["fixture_id"] = 9101
    legacy["clasificacion_observacion"] = "legacy_historica"
    prospectivo = _partido_fixture("PERDIDO", recomendacion=False)
    prospectivo["fixture_id"] = 9102
    prospectivo["clasificacion_observacion"] = "prospectiva_verificable"
    pending = _partido_fixture("PENDIENTE")
    pending["fixture_id"] = 9103
    pending["picks_valor"][0]["resultado_fuente"] = None
    unknown = _partido_fixture("GANADO")
    unknown["fixture_id"] = 9104
    unknown["picks_valor"][0]["resultado_fuente"] = "demo"
    estimated = _partido_fixture("GANADO")
    estimated["fixture_id"] = 9105
    estimated["picks_valor"][0]["resultado_estimado"] = True
    with patch("main.read_history", return_value=({"partidos": [legacy, prospectivo, pending, unknown, estimated]}, None)), \
         patch("main.partido_en_liga_habilitada", return_value=True):
        respuesta = main.obtener_historico()
    resumen = respuesta["resumen"]
    assert resumen["picks_verificados"] == 2
    assert resumen["ganados"] == 1
    assert resumen["perdidos"] == 1
    assert resumen["partidos_legacy"] == 1
    assert resumen["partidos_prospectivos_clasificados"] == 1
    assert resumen["partidos_sin_clasificacion"] == 3
    assert resumen["picks_legacy_confirmados"] == 1
    assert resumen["picks_pendientes"] == 1
    assert resumen["picks_estimados"] == 1
    assert resumen["picks_liquidados_sin_verificacion_oficial"] == 1
    assert "no equivalen al rendimiento prospectivo" in resumen["nota"]


if __name__ == "__main__":
    pruebas = [
        test_snapshot_identifica_precios_pareados_y_estado_prepartido,
        test_snapshot_probabilistico_se_conserva_sin_cuota_real,
        test_metricas_decision_excluyen_estimados_y_son_por_mercado,
        test_admin_endpoint_requires_configured_secret_and_valid_header,
        test_historico_guarda_snapshot_sin_escribirlo_de_nuevo_si_no_cambia,
        test_endpoint_publico_no_expone_snapshots_internos,
        test_resumen_historico_identifica_global_legacy_prospectivo_pendiente_y_sin_fuente,
    ]
    for prueba in pruebas:
        prueba()
        print("✅ PASÓ - {}".format(prueba.__name__))
    print("Evaluación EDGE: {}/{} pruebas pasaron".format(len(pruebas), len(pruebas)))
