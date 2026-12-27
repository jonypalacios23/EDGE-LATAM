from __future__ import annotations

from datetime import datetime, timedelta, timezone

from calibracion import INTEGRIDAD_VERSION, _observaciones, calibrar_probabilidad_detallada
from evaluacion import _comparar_brier, crear_snapshot, resumir_evidencia
from modelos_probabilidad import MODELO_VERSION, _coincide_equipo, _marcador_oficial, _misma_liga


def _row(captured_delta=-10, result_delta=2, probability=0.61, line=8.5, version=None, capture_after=False):
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=captured_delta + 5)
    captured = kickoff + timedelta(hours=1) if capture_after else kickoff - timedelta(hours=2)
    result_available = kickoff + timedelta(hours=result_delta)
    snapshot = {
        "snapshot_id": "snapshot-1",
        "fixture_id": 81,
        "capturado_en": captured.isoformat(),
        "pre_partido": True,
        "modelo_version": version or MODELO_VERSION,
        "integridad_version": INTEGRIDAD_VERSION,
        "mercados": [{"tipo": "corners_over_8_5", "linea": line, "probabilidad_base": probability}],
    }
    pick = {
        "tipo": "corners_over_8_5", "linea": 8.5,
        "resultado_pick": "GANADO", "resultado_estimado": False,
        "resultado_fuente": "API-Football", "resultado_disponible_en": result_available.isoformat(),
    }
    return {"fixture_id": 81, "fecha": kickoff.isoformat(), "es_finalizado": True, "predicciones": [snapshot], "picks_valor": [pick]}


def test_calibracion_ignora_legacy_sin_snapshot_y_conserva_base():
    legacy = {"fixture_id": 1, "fecha": "2026-01-01T00:00:00+00:00", "es_finalizado": True,
              "picks_valor": [{"tipo": "corners_over_8_5", "linea": 8.5, "probabilidad_base": .99,
                               "resultado_pick": "GANADO", "resultado_estimado": False,
                               "resultado_fuente": "API-Football"}]}
    calibrated, n, active, reason = calibrar_probabilidad_detallada(.61, "corners_over_8_5", [legacy], datetime.now(timezone.utc))
    assert (calibrated, n, active) == (.61, 0, False)
    assert "probabilidad base" in reason


def test_calibracion_exige_hora_utc_prepartido_linea_version_y_resultado_al_corte():
    corte = datetime.now(timezone.utc)
    valid = _row()
    assert len(_observaciones([valid], "corners_over_8_5", corte)) == 1
    after_kickoff = _row(capture_after=True)
    assert _observaciones([after_kickoff], "corners_over_8_5", corte) == []
    late_result = _row(result_delta=200)
    assert _observaciones([late_result], "corners_over_8_5", corte) == []
    wrong_line = _row(line=9.5)
    assert _observaciones([wrong_line], "corners_over_8_5", corte) == []
    wrong_version = _row(version="legacy-v0")
    assert _observaciones([wrong_version], "corners_over_8_5", corte) == []
    wrong_integrity_version = _row()
    wrong_integrity_version["predicciones"][0]["integridad_version"] = "legacy-integrity"
    assert _observaciones([wrong_integrity_version], "corners_over_8_5", corte) == []
    naive = _row()
    naive["predicciones"][0]["capturado_en"] = "2026-01-01T12:00:00"
    assert _observaciones([naive], "corners_over_8_5", corte) == []


def test_snapshot_valido_y_resultado_oficial_posterior_entran_a_calibracion():
    captured = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    kickoff = captured + timedelta(days=2)
    available = kickoff + timedelta(hours=2)
    partido = {
        "fixture_id": 99001,
        "fecha": kickoff.isoformat(),
        "modelo_version": MODELO_VERSION,
        "picks_valor": [{
            "tipo": "corners_over_8_5", "linea": 8.5,
            "probabilidad_base": 0.61, "probabilidad_real": 0.61,
            "tiene_valor": True,
        }],
    }
    snapshot = crear_snapshot(partido, ahora=captured)
    assert snapshot is not None
    partido["predicciones"] = [snapshot]
    partido["es_finalizado"] = True
    partido["picks_valor"][0].update({
        "resultado_pick": "GANADO", "resultado_estimado": False,
        "resultado_fuente": "API-Football",
        "resultado_disponible_en": available.isoformat(),
    })
    rows = _observaciones([partido], "corners_over_8_5", available + timedelta(days=1))
    assert rows == [(0.61, 1, kickoff, available)]


def test_calibracion_deduplica_snapshot_y_excluye_colision_de_contenido():
    now = datetime.now(timezone.utc)
    one = _row()
    assert len(_observaciones([one, one], "corners_over_8_5", now)) == 1
    conflicting = _row(probability=.72)
    assert _observaciones([one, conflicting], "corners_over_8_5", now) == []


def test_liga_homonima_requiere_id_o_pais_y_competicion_compuestos():
    base = {"league_id": None, "pais": "Colombia", "liga": "Primera B"}
    assert _misma_liga(base, "Primera B", 240, "Colombia")
    assert not _misma_liga({**base, "pais": "Jamaica"}, "Primera B", 240, "Colombia")
    assert not _misma_liga({"liga": "Primera B"}, "Primera B", None, "Colombia")
    assert _misma_liga({"league_id": 239, "pais": "X", "liga": "Homónima"}, "Other", 239, "Y")


def test_team_id_is_authoritative_when_both_sides_have_official_ids():
    partido = {"local_id": 1460, "local": "Popayan", "visitante_id": 9, "visitante": "Boca Juniors de Cali"}
    assert _coincide_equipo(partido, 1460, "Boca Juniors de Cali", "local")
    assert not _coincide_equipo(partido, 999, "Popayan", "local")


def test_score_provenance_is_required_and_raw_archive_marker_is_not_promoted():
    assert _marcador_oficial({"marcador_final": "2-1", "es_finalizado": True}) is None
    assert _marcador_oficial({
        "resultado_real": {"fuente": "API-Football", "marcador_local": 2, "marcador_visitante": 1}
    }) == (2, 1)
    assert _marcador_oficial({"resultado_fuente": "API Football", "marcador_final": "2-1"}) == (2, 1)


def test_pendientes_no_entran_a_denominador_de_resultados_evaluados():
    now = datetime.now(timezone.utc)
    partido = {
        "fixture_id": 100, "liga": "Prueba", "pais": "Colombia",
        "fecha": (now + timedelta(days=1)).isoformat(), "es_finalizado": False,
        "predicciones": [{"snapshot_id": "s1", "fixture_id": 100, "capturado_en": now.isoformat(),
                          "pre_partido": True, "modelo_version": MODELO_VERSION,
                          "mercados": [{"tipo": "corners_over_8_5", "linea": 8.5, "probabilidad_base": .6}]}],
        "picks_valor": [{"tipo": "corners_over_8_5", "linea": 8.5, "tiene_valor": False, "resultado_pick": "PENDIENTE"}],
    }
    summary = resumir_evidencia([partido])
    counts = summary["clasificacion_observaciones"]
    assert counts["partidos_analizados"] == 1
    assert counts["mercados_analizados"] == 5
    assert counts["resultados_oficiales"] == 0
    assert counts["resultados_pendientes"] == 1


def test_intervalo_temporal_es_reportado_insuficiente_o_reproducible():
    small = _comparar_brier([(0.6, 0.5, 1)] * 5, ["2026-01-01"] * 5)
    assert small["intervalo_diferencia_brier_99_bloques_temporales"] is None
    pairs = [(0.6, 0.5, i % 2) for i in range(30)]
    dates = ["2026-01-{:02d}".format(i + 1) for i in range(30)]
    one = _comparar_brier(pairs, dates, semilla=7)
    two = _comparar_brier(pairs, dates, semilla=7)
    assert one["intervalo_diferencia_brier_99_bloques_temporales"] == two["intervalo_diferencia_brier_99_bloques_temporales"]
    assert "99%" in one["metodo_intervalo_brier"]


def test_evaluacion_separa_mismo_modelo_por_version_de_integridad():
    now = datetime.now(timezone.utc)
    base = {
        "fixture_id": 881,
        "liga": "Liga de prueba", "league_id": 9, "pais": "País",
        "fecha": (now - timedelta(days=3)).isoformat(), "es_finalizado": True,
        "picks_valor": [{
            "tipo": "corners_over_8_5", "linea": 8.5,
            "probabilidad_base": .6, "resultado_pick": "GANADO",
            "resultado_estimado": False, "resultado_fuente": "API-Football",
        }],
    }
    partidos = []
    for idx, integridad in enumerate(("edge-latam-integridad-b1.0", INTEGRIDAD_VERSION)):
        partido = {**base, "fixture_id": 881 + idx, "predicciones": [{
            "snapshot_id": "integrity-{}".format(idx), "fixture_id": 881 + idx,
            "capturado_en": (now - timedelta(days=4)).isoformat(),
            "pre_partido": True, "modelo_version": MODELO_VERSION,
            "integridad_version": integridad,
            "mercados": [{"tipo": "corners_over_8_5", "linea": 8.5,
                          "probabilidad_base": .6}],
        }]}
        partidos.append(partido)
    groups = resumir_evidencia(partidos)["mercados"]
    relevant = [g for g in groups if g["mercado"] == "corners_over_8_5"]
    assert len(relevant) == 2
    assert {g["integridad_version"] for g in relevant} == {
        "edge-latam-integridad-b1.0", INTEGRIDAD_VERSION,
    }


if __name__ == "__main__":
    tests = [value for name, value in globals().copy().items() if name.startswith("test_")]
    for test in tests:
        test()
        print("✅ PASÓ - {}".format(test.__name__))
    print("Integridad científica: {}/{} pruebas pasaron".format(len(tests), len(tests)))
