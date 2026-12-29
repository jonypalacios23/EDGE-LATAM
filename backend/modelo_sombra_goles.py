"""Frozen B4.3 goal candidate, recorded separately from product V1 signals."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import exp, lgamma, log
from typing import Dict, List, Optional, Tuple

if __package__:
    from .modelos_probabilidad import _marcador_oficial, probabilidad_poisson_over
    from .valor import PROMEDIOS_LIGA, _liga_key
else:
    from modelos_probabilidad import _marcador_oficial, probabilidad_poisson_over
    from valor import PROMEDIOS_LIGA, _liga_key


MODEL_ID = "B43-GOALS-TEAMFORCE-2024-SELECTED"
MODEL_VERSION = "edge-latam-b43-goals-shadow-r1"
MARKET = "goles_over_2_5"
LINE = 2.5
GAP = timedelta(hours=48)
PRIOR_N = 30.0
MIN_LEAGUE_HISTORY = 100
HALF_LIFE_DAYS = {"39": 1460.0, "72": 365.0, "239": 365.0, "268": 730.0}


def _utc(value: object) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _weight(kickoff: datetime, reference: datetime, half_life: float) -> float:
    age_days = max(0.0, (reference - kickoff).total_seconds() / 86400.0)
    return 0.5 ** (age_days / half_life)


def _mean(rows: List[Tuple[float, datetime]], reference: datetime, half_life: float, prior: float) -> float:
    if not rows:
        return prior
    weighted = [(value, _weight(kickoff, reference, half_life)) for value, kickoff in rows]
    return sum(value * weight for value, weight in weighted) / sum(weight for _, weight in weighted)


def _shrunk(rows: List[Tuple[float, datetime]], reference: datetime, half_life: float, prior: float) -> float:
    if not rows:
        return prior
    weighted = [(value, _weight(kickoff, reference, half_life)) for value, kickoff in rows]
    weight_sum = sum(weight for _, weight in weighted)
    return (sum(value * weight for value, weight in weighted) + PRIOR_N * prior) / (weight_sum + PRIOR_N)


def calcular_sombra_goles(partido: Dict[str, object], historial: object) -> Optional[Dict[str, object]]:
    """Calculate the frozen candidate from verified scores at least 48h old.

    No odds, stake, value classification or V1 pick is created or changed.
    """
    league_id = str(partido.get("league_id") or "").strip()
    half_life = HALF_LIFE_DAYS.get(league_id)
    kickoff = _utc(partido.get("fecha"))
    home_id, away_id = str(partido.get("local_id") or "").strip(), str(partido.get("visitante_id") or "").strip()
    if not half_life or kickoff is None or not home_id or not away_id or home_id == away_id:
        return None

    cutoff = kickoff - GAP
    eligible: List[Dict[str, object]] = []
    seen = set()
    for row in historial if isinstance(historial, list) else []:
        if not isinstance(row, dict) or str(row.get("league_id") or "").strip() != league_id:
            continue
        if row.get("identity_conflict") is True or row.get("cuarentena") is True:
            continue
        row_kickoff = _utc(row.get("fecha")) or _utc(row.get("fecha_local"))
        if row_kickoff is None or row_kickoff > cutoff:
            continue
        fixture_id = str(row.get("fixture_id") or "")
        if not fixture_id or fixture_id in seen:
            continue
        home = str(row.get("local_id") or "").strip()
        away = str(row.get("visitante_id") or "").strip()
        if not home or not away or home == away:
            continue
        score = _marcador_oficial(row)
        if score is None:
            continue
        seen.add(fixture_id)
        eligible.append({"kickoff": row_kickoff, "home_id": home, "away_id": away, "home_goals": score[0], "away_goals": score[1]})
    if len(eligible) < MIN_LEAGUE_HISTORY:
        return None

    prior = PROMEDIOS_LIGA[_liga_key(partido)]
    home_league = [(float(row["home_goals"]), row["kickoff"]) for row in eligible]
    away_league = [(float(row["away_goals"]), row["kickoff"]) for row in eligible]
    prior_home = _mean(home_league, kickoff, half_life, float(prior["goles_local"]))
    prior_away = _mean(away_league, kickoff, half_life, float(prior["goles_visitante"]))

    home_for = [(float(row["home_goals"]), row["kickoff"]) for row in eligible if row["home_id"] == home_id]
    home_against = [(float(row["away_goals"]), row["kickoff"]) for row in eligible if row["home_id"] == home_id]
    away_for = [(float(row["away_goals"]), row["kickoff"]) for row in eligible if row["away_id"] == away_id]
    away_against = [(float(row["home_goals"]), row["kickoff"]) for row in eligible if row["away_id"] == away_id]
    attack_home = _shrunk(home_for, kickoff, half_life, prior_home)
    defence_home = _shrunk(home_against, kickoff, half_life, prior_away)
    attack_away = _shrunk(away_for, kickoff, half_life, prior_away)
    defence_away = _shrunk(away_against, kickoff, half_life, prior_home)
    lambda_home = max(0.01, attack_home * defence_away / max(0.1, prior_home))
    lambda_away = max(0.01, attack_away * defence_home / max(0.1, prior_away))
    probability = probabilidad_poisson_over(lambda_home + lambda_away, LINE)
    latest = max(row["kickoff"] for row in eligible)
    return {
        "model_id": MODEL_ID,
        "model_version": MODEL_VERSION,
        "market": MARKET,
        "line": LINE,
        "probability": probability,
        "lambda_home": lambda_home,
        "lambda_away": lambda_away,
        "half_life_days": half_life,
        "prior_strength": PRIOR_N,
        "league_history_n": len(eligible),
        "home_venue_history_n": len(home_for),
        "away_venue_history_n": len(away_for),
        "latest_training_kickoff_utc": latest.isoformat(),
        "cutoff_utc": cutoff.isoformat(),
        "shadow_only": True,
    }
