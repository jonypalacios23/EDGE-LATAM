"""Conservative cross-source card validation for official fixture payloads.

This module is deliberately independent of transport and storage. Missing values
remain missing unless player totals and classified match events agree by team.
Numeric source conflicts are quarantined instead of resolved by majority vote.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple


_YELLOW = "yellow"
_RED = "red"


def _team_ids(home_id: object, away_id: object) -> Optional[Tuple[str, str]]:
    home, away = str(home_id or "").strip(), str(away_id or "").strip()
    if not home or not away or home == away:
        return None
    return home, away


def _integer(value: object) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result >= 0 and str(value).strip() in {str(result), f"{result}.0"} else None


def _aggregate_counts(payload: object, ids: Tuple[str, str]) -> Optional[Dict[str, Dict[str, Optional[int]]]]:
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, list):
        return None
    rows: Dict[str, Dict[str, Optional[int]]] = {}
    for team in response:
        if not isinstance(team, dict) or not isinstance(team.get("team"), dict):
            return None
        team_id = str(team["team"].get("id") or "")
        if team_id not in ids or team_id in rows:
            return None
        statistics = team.get("statistics")
        if not isinstance(statistics, list):
            return None
        values: Dict[str, Optional[int]] = {_YELLOW: None, _RED: None}
        for stat in statistics:
            if not isinstance(stat, dict):
                continue
            name = str(stat.get("type") or "").casefold()
            if name == "yellow cards":
                values[_YELLOW] = _integer(stat.get("value"))
            elif name == "red cards":
                values[_RED] = _integer(stat.get("value"))
        rows[team_id] = values
    return rows if set(rows) == set(ids) else None


def _event_counts(payload: object, ids: Tuple[str, str]) -> Optional[Dict[str, Dict[str, Optional[int]]]]:
    events = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        return None
    rows: Dict[str, Dict[str, Optional[int]]] = {
        team_id: {_YELLOW: 0, _RED: 0} for team_id in ids
    }
    for event in events:
        if not isinstance(event, dict) or str(event.get("type") or "").casefold() != "card":
            continue
        team = event.get("team")
        team_id = str(team.get("id") or "") if isinstance(team, dict) else ""
        detail = str(event.get("detail") or "").casefold()
        if team_id not in rows:
            return None
        if "second yellow" in detail or "red card" in detail:
            rows[team_id][_RED] = int(rows[team_id][_RED] or 0) + 1
        elif "yellow card" in detail:
            rows[team_id][_YELLOW] = int(rows[team_id][_YELLOW] or 0) + 1
        else:
            # An unclassified disciplinary event makes this source incomplete.
            return None
    return rows


def _player_counts(payload: object, ids: Tuple[str, str]) -> Optional[Dict[str, Dict[str, Optional[int]]]]:
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, list):
        return None
    rows: Dict[str, Dict[str, Optional[int]]] = {}
    for team in response:
        if not isinstance(team, dict) or not isinstance(team.get("team"), dict):
            return None
        team_id = str(team["team"].get("id") or "")
        players = team.get("players")
        if team_id not in ids or team_id in rows or not isinstance(players, list):
            return None
        sums = {_YELLOW: 0, _RED: 0}
        for player_row in players:
            if not isinstance(player_row, dict):
                return None
            stats_rows = player_row.get("statistics")
            if not isinstance(stats_rows, list):
                return None
            if not stats_rows:
                # A player with no fixture statistics is not evidence of zero cards.
                return None
            if len(stats_rows) != 1 or not isinstance(stats_rows[0], dict):
                return None
            stats = stats_rows[0]
            games = stats.get("games") if isinstance(stats.get("games"), dict) else {}
            minutes = _integer(games.get("minutes"))
            cards = stats.get("cards")
            if minutes == 0:
                continue
            if not isinstance(cards, dict):
                return None
            yellow, red = _integer(cards.get("yellow")), _integer(cards.get("red"))
            if yellow is None or red is None:
                return None
            sums[_YELLOW] += yellow
            sums[_RED] += red
        rows[team_id] = sums
    return rows if set(rows) == set(ids) else None


def _resolve_source_counts(
    aggregate: Optional[Dict[str, Dict[str, Optional[int]]]],
    players: Optional[Dict[str, Dict[str, Optional[int]]]],
    events: Optional[Dict[str, Dict[str, Optional[int]]]],
    ids: Tuple[str, str],
    category: str,
) -> Tuple[Optional[int], str]:
    source_values = {
        "aggregate": [aggregate.get(team_id, {}).get(category) for team_id in ids] if aggregate else None,
        "players": [players.get(team_id, {}).get(category) for team_id in ids] if players else None,
        "events": [events.get(team_id, {}).get(category) for team_id in ids] if events else None,
    }
    numeric = {name: value for name, value in source_values.items() if value is not None and all(v is not None for v in value)}
    if len(numeric) >= 2:
        distinct = {tuple(values) for values in numeric.values()}
        if len(distinct) > 1:
            return None, "CONFLICTO_NUMERICO"
        agreed = next(iter(distinct))
        if len(numeric) == 3:
            return sum(agreed), "ACUERDO_TRES_FUENTES"
        if "aggregate" not in numeric and {"players", "events"}.issubset(numeric):
            return sum(agreed), "NULO_RESUELTO_POR_CONSENSO_JUGADORES_EVENTOS"
        return sum(agreed), "ACUERDO_DOS_FUENTES"
    if "aggregate" in numeric:
        # Preserve an explicit provider statistic when corroboration is unavailable.
        return sum(numeric["aggregate"]), "AGREGADO_OFICIAL_SIN_CORROBORACION_COMPLETA"
    return None, "INCOMPLETO_SIN_CONSENSO"


def reconcile_cards(
    aggregate_payload: object,
    player_payload: object,
    event_payload: object,
    home_id: object,
    away_id: object,
) -> Dict[str, object]:
    """Return totals plus source-level status, never treating null as zero."""
    ids = _team_ids(home_id, away_id)
    if ids is None:
        return {
            "yellow_total": None, "red_total": None, "combined_total": None,
            "quality": "IDENTIDAD_DE_EQUIPOS_INVALIDA", "needs_player_audit": True,
            "yellow_status": "IDENTIDAD_NO_VERIFICABLE", "red_status": "IDENTIDAD_NO_VERIFICABLE",
        }
    aggregate = _aggregate_counts(aggregate_payload, ids)
    players = _player_counts(player_payload, ids)
    events = _event_counts(event_payload, ids)
    yellow, yellow_status = _resolve_source_counts(aggregate, players, events, ids, _YELLOW)
    red, red_status = _resolve_source_counts(aggregate, players, events, ids, _RED)
    conflict = "CONFLICTO_NUMERICO" in {yellow_status, red_status}
    combined = yellow + red if yellow is not None and red is not None and not conflict else None
    needs_player_audit = (
        aggregate is None
        or events is None
        or yellow_status in {"CONFLICTO_NUMERICO", "INCOMPLETO_SIN_CONSENSO"}
        or red_status in {"CONFLICTO_NUMERICO", "INCOMPLETO_SIN_CONSENSO"}
    )
    quality = "CONFLICTO_NUMERICO" if conflict else (
        "INCOMPLETO_SIN_CONSENSO" if combined is None else
        "NULO_RESUELTO_POR_CONSENSO" if "NULO_RESUELTO_POR_CONSENSO_JUGADORES_EVENTOS" in {yellow_status, red_status} else
        "VERIFICADO_TRES_FUENTES" if yellow_status == red_status == "ACUERDO_TRES_FUENTES" else
        "VERIFICADO_CON_FUENTES_DISPONIBLES"
    )
    return {
        "yellow_total": yellow,
        "red_total": red,
        "combined_total": combined,
        "events_total": sum(sum(values.values()) for values in events.values()) if events else None,
        "players_yellow_total": sum(sum_map.get(_YELLOW, 0) for sum_map in players.values()) if players else None,
        "players_red_total": sum(sum_map.get(_RED, 0) for sum_map in players.values()) if players else None,
        "quality": quality,
        "yellow_status": yellow_status,
        "red_status": red_status,
        "needs_player_audit": needs_player_audit,
    }
