"""Offline tests for conservative card-source verification."""
from __future__ import annotations

from unittest.mock import patch

import api_football
from card_quality import reconcile_cards
from operation_errors import OperationalError


HOME, AWAY = 101, 202


def aggregate(yh=2, rh=0, ya=3, ra=0):
    return {"response": [
        {"team": {"id": HOME}, "statistics": [
            {"type": "Yellow Cards", "value": yh}, {"type": "Red Cards", "value": rh},
        ]},
        {"team": {"id": AWAY}, "statistics": [
            {"type": "Yellow Cards", "value": ya}, {"type": "Red Cards", "value": ra},
        ]},
    ]}


def events(yellow_home=2, red_home=0, yellow_away=3, red_away=0):
    rows = []
    for team_id, yellows, reds in ((HOME, yellow_home, red_home), (AWAY, yellow_away, red_away)):
        rows.extend({"type": "Card", "detail": "Yellow Card", "team": {"id": team_id}} for _ in range(yellows))
        rows.extend({"type": "Card", "detail": "Red Card", "team": {"id": team_id}} for _ in range(reds))
    return {"response": rows}


def players(yellow_home=2, red_home=0, yellow_away=3, red_away=0):
    response = []
    for team_id, yellow, red in ((HOME, yellow_home, red_home), (AWAY, yellow_away, red_away)):
        response.append({"team": {"id": team_id}, "players": [{
            "statistics": [{"games": {"minutes": 90}, "cards": {"yellow": yellow, "red": red}}],
        }]})
    return {"response": response}


def test_three_sources_agree_and_preserve_yellow_red_separately():
    result = reconcile_cards(aggregate(), players(), events(), HOME, AWAY)
    assert result["yellow_total"] == 5
    assert result["red_total"] == 0
    assert result["combined_total"] == 5
    assert result["quality"] == "VERIFICADO_TRES_FUENTES"


def test_null_aggregate_is_resolved_only_by_player_event_consensus():
    result = reconcile_cards(aggregate(rh=None, ra=None), players(), events(), HOME, AWAY)
    assert result["red_total"] == 0
    assert result["red_status"] == "NULO_RESUELTO_POR_CONSENSO_JUGADORES_EVENTOS"
    assert result["combined_total"] == 5


def test_numeric_conflict_is_quarantined_even_if_two_sources_agree():
    result = reconcile_cards(aggregate(rh=1), players(), events(), HOME, AWAY)
    assert result["red_total"] is None
    assert result["combined_total"] is None
    assert result["quality"] == "CONFLICTO_NUMERICO"


def test_missing_event_detail_does_not_become_zero():
    payload = {"response": [{"type": "Card", "detail": "Disciplinary action", "team": {"id": HOME}}]}
    result = reconcile_cards(aggregate(rh=None, ra=None), None, payload, HOME, AWAY)
    assert result["red_total"] is None
    assert result["combined_total"] is None
    assert result["quality"] == "INCOMPLETO_SIN_CONSENSO"


def test_completed_fixture_fetches_players_only_when_card_audit_needs_resolution():
    stats, event_rows, player_rows = aggregate(rh=None, ra=None), events(), players()
    seen = []

    def fake_get(path, params):
        seen.append(path)
        return {
            "fixtures/statistics": stats,
            "fixtures/events": event_rows,
            "fixtures/players": player_rows,
        }[path]

    api_football._STATS_CACHE.pop(890001, None)
    with patch.object(api_football, "_get_json", side_effect=fake_get):
        result = api_football._stats_for_fixture(890001, HOME, AWAY, verify_players=True)
    assert seen == ["fixtures/statistics", "fixtures/events", "fixtures/players"]
    assert result["tarjetas_total"] == 5
    assert result["tarjetas_rojas_total"] == 0
    assert result["tarjetas_calidad"]["estado"] == "NULO_RESUELTO_POR_CONSENSO"


def test_clean_aggregate_and_events_do_not_add_player_query():
    seen = []

    def fake_get(path, params):
        seen.append(path)
        return {"fixtures/statistics": aggregate(), "fixtures/events": events()}[path]

    api_football._STATS_CACHE.pop(890002, None)
    with patch.object(api_football, "_get_json", side_effect=fake_get):
        result = api_football._stats_for_fixture(890002, HOME, AWAY, verify_players=True)
    assert seen == ["fixtures/statistics", "fixtures/events"]
    assert result["tarjetas_total"] == 5
    assert result["tarjetas_calidad"]["estado"] == "VERIFICADO_CON_FUENTES_DISPONIBLES"
    assert result["tarjetas_calidad"]["player_audit_attempted"] is False


def test_quota_error_during_conditional_player_audit_propagates():
    def fake_get(path, params):
        if path == "fixtures/statistics":
            return aggregate(rh=None, ra=None)
        if path == "fixtures/events":
            return events()
        raise OperationalError("api_quota", "API_QUOTA_SUSPENDED", "quota guard", retryable=False)

    api_football._STATS_CACHE.pop(890003, None)
    with patch.object(api_football, "_get_json", side_effect=fake_get):
        try:
            api_football._stats_for_fixture(890003, HOME, AWAY, verify_players=True)
        except OperationalError as error:
            assert error.code == "API_QUOTA_SUSPENDED"
        else:
            raise AssertionError("La cuota suspendida debe detener la operación")


def main():
    tests = [value for name, value in globals().copy().items() if name.startswith("test_")]
    for test in tests:
        test()
        print("✅ PASÓ - {}".format(test.__name__))
    print("Calidad de tarjetas: {}/{} pruebas pasaron".format(len(tests), len(tests)))


if __name__ == "__main__":
    main()
