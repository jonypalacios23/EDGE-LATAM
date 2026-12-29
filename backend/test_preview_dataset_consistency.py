"""Check that Preview summaries can be reproduced from the frozen demo rows."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_dataset_version_and_superseded_fixture_are_traceable():
    current = json.loads((ROOT / "backend" / "preview_dataset.json").read_text(encoding="utf-8"))
    previous_path = ROOT / "backend" / "preview_dataset_1.0.0.json"
    previous = json.loads(previous_path.read_text(encoding="utf-8"))
    assert current["metadata"]["version"] == "demo-1.0.1"
    assert current["metadata"]["supersedes"] == "demo-1.0.0"
    assert current["metadata"]["reference_date"] == "2026-12-26"
    assert previous["metadata"]["version"] == "demo-1.0.0"
    # Frozen SHA-256 pins the original file without requiring Git history in CI.
    assert hashlib.sha256(previous_path.read_bytes()).hexdigest() == "6a0e6ee6dab5cf8432383afdca38ff1246910977e19b6f9ee19d6b50a595aea2"


def test_board_and_today_counters_match_materialized_rows():
    data = json.loads((ROOT / "backend" / "preview_dataset.json").read_text(encoding="utf-8"))
    board = data["partidos"]
    matches = board["partidos"]
    active = [match for match in matches if not match.get("es_finalizado")]
    active_picks = [pick for match in active for pick in match["picks_valor"]]
    assert len(matches) == board["total_partidos_api"] == 3
    assert len(active) == board["total_partidos_analizados"] == 2
    assert len(active_picks) == board["total_mercados_analizados"] == 10
    assert sum(bool(pick.get("tiene_valor")) for pick in active_picks) == board["total_picks_valor"] == 2
    assert sum(not bool(pick.get("tiene_valor")) for pick in active_picks) == board["total_mercados_sin_valor"] == 8
    assert "denominador" in board["definiciones_resumen"]["total_mercados_analizados"]
    assert sum(int(match.get("total_picks_pendientes", 0)) for match in active) == board["total_picks_pendientes"] == 10
    today = data["partidos_hoy"]
    assert today["total_filtrado"] == len(today["partidos"]) == 3
    assert [match["fixture_id"] for match in today["partidos"]] == [match["fixture_id"] for match in matches]


def test_market_probability_edge_and_classification_reproduce_from_fixture_rows():
    data = json.loads((ROOT / "backend" / "preview_dataset.json").read_text(encoding="utf-8"))
    for match in data["partidos"]["partidos"]:
        for pick in match["picks_valor"]:
            implied = 100 / float(pick["cuota"])
            assert abs(implied - float(pick["probabilidad_implicita_pct"])) <= 0.11
            assert abs((float(pick["probabilidad_real_pct"]) - implied) - float(pick["edge_pct"])) <= 0.11
            assert bool(pick["tiene_valor"]) == (float(pick["edge_pct"]) >= 8.0)
    finished = next(match for match in data["partidos"]["partidos"] if match["es_finalizado"])
    for pick in finished["picks_valor"]:
        if pick["tipo"] == "doble_oportunidad_1x":
            continue
        total = pick["total_real"]
        expected = "GANADO" if total > pick["linea"] else "PERDIDO"
        assert pick["resultado_pick"] == expected


def test_historic_and_admin_summaries_do_not_claim_synthetic_performance():
    data = json.loads((ROOT / "backend" / "preview_dataset.json").read_text(encoding="utf-8"))
    history = data["historico"]
    summary = history["resumen"]
    picks = [pick for match in history["partidos"] for pick in match["picks_valor"]]
    assert summary["partidos"] == len(history["partidos"]) == 2
    assert summary["picks_sinteticos"] == len(picks) == 7
    assert summary["ganados_sinteticos"] == sum(p["resultado_pick"] == "GANADO" for p in picks) == 3
    assert summary["perdidos_sinteticos"] == sum(p["resultado_pick"] == "PERDIDO" for p in picks) == 4
    assert summary["picks_verificados"] == summary["ganados"] == summary["perdidos"] == 0
    assert summary["porcentaje_acierto"] is None
    assert all(pick.get("resultado_demo") is True for pick in picks)
    admin = data["admin_metricas"]
    assert admin["datos_historicos"] == 2
    assert admin["datos_sinteticos_excluidos"] == 7
    assert len(admin["mercados"]) == 7
    assert {market["liga"] for market in admin["mercados"]} == {"Primera A", "Primera B"}
    assert sum(market["resultados_sinteticos_excluidos"] for market in admin["mercados"]) == 7
    for market in admin["mercados"]:
        assert market["partidos_finalizados_oficiales"] == 0
        assert market["n_picks_con_cuotas_reales"] == 0
        assert market["capturas_cierre_prepartido_evaluadas"] == 0
        for key in ("brier_modelo_con_cuotas_pareadas", "brier_mercado_sin_margen", "vpp", "vpn", "sensibilidad", "especificidad", "roi_por_unidad"):
            assert market[key] is None


if __name__ == "__main__":
    tests = [
        test_dataset_version_and_superseded_fixture_are_traceable,
        test_board_and_today_counters_match_materialized_rows,
        test_market_probability_edge_and_classification_reproduce_from_fixture_rows,
        test_historic_and_admin_summaries_do_not_claim_synthetic_performance,
    ]
    for test in tests:
        test()
        print("✅ PASÓ - {}".format(test.__name__))
    print("Dataset Preview: {}/{} pruebas pasaron".format(len(tests), len(tests)))
