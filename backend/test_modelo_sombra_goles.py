"""Offline regression tests for goal shadow capture and isolated evaluation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from evaluacion import crear_snapshot, resumir_evidencia
from modelo_sombra_goles import MODEL_ID, MODEL_VERSION, calcular_sombra_goles
from modelos_probabilidad import MODELO_VERSION


def _history(target_kickoff):
    rows = []
    for idx in range(120):
        kickoff = target_kickoff - timedelta(days=5 + idx)
        home_id = 1 if idx % 2 else (10 + idx % 8)
        away_id = 2 if idx % 3 else (20 + idx % 9)
        rows.append({
            "fixture_id": 1000 + idx,
            "league_id": 239,
            "fecha": kickoff.isoformat(),
            "local_id": home_id,
            "visitante_id": away_id,
            "es_finalizado": True,
            "resultado_real": {
                "fuente": "API-Football",
                "marcador_local": idx % 4,
                "marcador_visitante": (idx + 1) % 3,
            },
        })
    return rows


def test_candidate_uses_strict_48_hour_cutoff_and_ignores_future_rows():
    kickoff = datetime(2026, 12, 29, 20, tzinfo=timezone.utc)
    target = {"fixture_id": 999, "league_id": 239, "fecha": kickoff.isoformat(), "local_id": 1, "visitante_id": 2}
    history = _history(kickoff)
    candidate = calcular_sombra_goles(target, history)
    assert candidate and candidate["model_id"] == MODEL_ID
    assert candidate["model_version"] == MODEL_VERSION
    assert datetime.fromisoformat(candidate["latest_training_kickoff_utc"]) <= kickoff - timedelta(hours=48)
    future = dict(history[0], fixture_id=2000, fecha=(kickoff - timedelta(hours=47)).isoformat(),
                  resultado_real={"fuente": "API-Football", "marcador_local": 20, "marcador_visitante": 0})
    assert calcular_sombra_goles(target, history + [future]) == candidate


def test_candidate_rejects_unsupported_league_and_unverified_legacy_scores():
    kickoff = datetime(2026, 12, 29, 20, tzinfo=timezone.utc)
    target = {"league_id": 999, "fecha": kickoff.isoformat(), "local_id": 1, "visitante_id": 2}
    assert calcular_sombra_goles(target, _history(kickoff)) is None
    target["league_id"] = 239
    legacy = _history(kickoff)
    for row in legacy:
        row.pop("resultado_real")
        row["marcador_final"] = "2-0"
    assert calcular_sombra_goles(target, legacy) is None


def test_shadow_snapshot_does_not_change_v1_market_and_has_own_evaluation_bucket():
    kickoff = datetime(2026, 12, 30, 20, tzinfo=timezone.utc)
    target = {
        "fixture_id": 999, "league_id": 239, "liga": "Primera A", "pais": "Colombia",
        "fecha": kickoff.isoformat(), "local_id": 1, "visitante_id": 2,
        "modelo_version": MODELO_VERSION,
        "picks_valor": [{"tipo": "goles_over_2_5", "linea": 2.5,
                          "probabilidad_base": .57, "probabilidad_real": .57,
                          "tiene_valor": False}],
    }
    candidate = calcular_sombra_goles(target, _history(kickoff))
    assert candidate is not None
    target["modelos_sombra"] = [candidate]
    snapshot = crear_snapshot(target, ahora=kickoff - timedelta(hours=3), tipo_captura="cierre_prepartido_15m")
    assert snapshot["modelo_version"] == MODELO_VERSION
    assert snapshot["mercados"][0]["probabilidad_base"] == .57
    assert snapshot["modelos_sombra"][0]["model_version"] == MODEL_VERSION
    assert snapshot["snapshot_id"]
    target["predicciones"] = [snapshot]
    target["es_finalizado"] = True
    target["picks_valor"][0].update({
        "resultado_pick": "GANADO", "resultado_estimado": False,
        "resultado_fuente": "API-Football", "total_real": 3,
    })
    report = resumir_evidencia([target])
    assert len(report["modelos_sombra"]) == 1
    shadow_metrics = report["modelos_sombra"][0]
    assert shadow_metrics["model_id"] == MODEL_ID
    assert shadow_metrics["resultados_oficiales_evaluables"] == 1
    assert shadow_metrics["brier_shadow"] == (candidate["probability"] - 1) ** 2
    v1 = next(item for item in report["mercados"] if item["mercado"] == "goles_over_2_5")
    assert v1["brier_probabilidad_archivada"] == (.57 - 1) ** 2


def main():
    tests = [value for name, value in globals().copy().items() if name.startswith("test_")]
    for test in tests:
        test()
        print("✅ PASÓ - {}".format(test.__name__))
    print("Modelo sombra goles: {}/{} pruebas pasaron".format(len(tests), len(tests)))


if __name__ == "__main__":
    main()
