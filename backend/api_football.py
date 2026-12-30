from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from .card_quality import reconcile_cards
    from .api_quota import api_process, record_response_headers, reserve_api_request
    from .operation_errors import OperationalError, correlation_id
    from .preview_mode import is_vercel_preview
else:
    from card_quality import reconcile_cards
    from api_quota import api_process, record_response_headers, reserve_api_request
    from operation_errors import OperationalError, correlation_id
    from preview_mode import is_vercel_preview


API_BASE = "https://v3.football.api-sports.io"
API_KEY_ENV = "API_FOOTBALL_KEY"
LEAGUE_ID = 239
LEAGUE_IDS = [239, 240]  # 239 Primera A, 240 Primera B
SEASON = 2026
TIMEOUT_SECONDS = 15
ODDS_CACHE_SECONDS = 3 * 60 * 60
FINAL_STATUSES = {"FT", "AET", "PEN"}
LIVE_STATUSES = {"1H", "HT", "2H", "ET", "BT", "P", "LIVE"}
CANCEL_STATUSES = {"PST", "CANC", "ABD", "AWD", "WO"}
_ODDS_CACHE: Dict[int, Tuple[float, Dict[str, Dict[str, object]], bool]] = {}
_ODDS_LOCK = threading.RLock()
_STATS_CACHE: Dict[int, Tuple[float, Dict[str, object]]] = {}
_STATS_LOCK = threading.RLock()
_FIXTURE_CACHE: Dict[int, Tuple[float, Dict[str, object]]] = {}
_FIXTURE_LOCK = threading.RLock()


def _safe_api_log(event: str, fixture_id: object, stage: str, error: object = None) -> None:
    code = error.code if isinstance(error, OperationalError) else type(error).__name__ if error is not None else None
    entry = {
        "event": event,
        "dependency": "api_football",
        "stage": stage,
        "fixture_id": fixture_id,
        "code": code,
        "correlation_id": correlation_id(),
    }
    if isinstance(error, OperationalError):
        entry["provider_status"] = error.provider_status
    print(json.dumps(entry, sort_keys=True))
_API_RESPONSE_CACHE: Dict[tuple, Tuple[float, Dict[str, object]]] = {}
_API_RESPONSE_LOCK = threading.RLock()


def _bloquear_api_preview() -> None:
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_PROVIDER_DISABLED",
            "API-Football está deshabilitada en Preview", status_code=503, retryable=False,
        )


def _response_cache_ttl(endpoint: str, params: Dict[str, object]) -> int:
    """Short-lived cache for repeat reads; odds keep their dedicated 3h cache."""
    if endpoint == "fixtures" and "date" in params:
        return 360
    if endpoint == "fixtures" and "id" in params:
        return 45
    if endpoint in {"fixtures/statistics", "fixtures/events", "fixtures/players"}:
        return 360
    if endpoint == "fixtures" and "team" in params:
        return 900
    return 0


def _load_api_key(env_path: Optional[Path] = None) -> Optional[str]:
    """Read the key from the process environment first, then the repo-root .env."""
    api_key = os.environ.get(API_KEY_ENV)
    if api_key:
        return api_key.strip() or None

    path = env_path or (Path(__file__).resolve().parents[1] / ".env")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    for line in lines:
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("export "):
            entry = entry[len("export "):].strip()
        name, separator, value = entry.partition("=")
        if not separator or name.strip() != API_KEY_ENV:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        return value or None
    return None


def _headers() -> Dict[str, str]:
    _bloquear_api_preview()
    api_key = _load_api_key()
    if not api_key:
        raise OperationalError(
            "api_football", "CONFIG_API_KEY_MISSING",
            "API-Football no está configurada", retryable=False,
        )
    return {"x-apisports-key": api_key, "Accept": "application/json"}


def _normalizar_texto(valor: object) -> str:
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    return "".join(caracter for caracter in texto if not unicodedata.combining(caracter))


def _linea_de_valor(valor: Dict[str, object]) -> Optional[float]:
    handicap = valor.get("handicap")
    try:
        if handicap is not None:
            return float(str(handicap).replace(",", "."))
    except (TypeError, ValueError):
        pass
    texto = str(valor.get("value", ""))
    match = re.search(r"(?:over|under|mas|menos|\+|-)\s*([0-9]+(?:[.,][0-9]+)?)", texto, re.I)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def _tipo_odds(bet_name: object) -> Optional[str]:
    nombre = _normalizar_texto(bet_name)
    if "corner" in nombre:
        return "corners_over_8_5"
    if "card" in nombre or "booking" in nombre:
        return "tarjetas_over_4_5"
    if "shot" in nombre and ("target" in nombre or "goal" in nombre):
        return "tiros_over_8_5"
    if "goal" in nombre and ("over" in nombre or "under" in nombre or "total" in nombre):
        return "goles_over_2_5"
    return None


_ODDS_LINEAS = {
    "corners_over_8_5": 8.5,
    "goles_over_2_5": 2.5,
    "tarjetas_over_4_5": 4.5,
    "tiros_over_8_5": 8.5,
}


def _parse_odds(payload: Dict[str, object]) -> Dict[str, Dict[str, object]]:
    """Return exact-line Over/Under pairs; never mix books or market lines."""
    response = payload.get("response", [])
    por_mercado: Dict[str, Dict[str, object]] = {}
    for fila in response if isinstance(response, list) else []:
        bookmakers = fila.get("bookmakers", []) if isinstance(fila, dict) else []
        for bookmaker in bookmakers if isinstance(bookmakers, list) else []:
            nombre_casa = str(bookmaker.get("name", "")) if isinstance(bookmaker, dict) else ""
            id_casa = bookmaker.get("id") if isinstance(bookmaker, dict) else None
            bets = bookmaker.get("bets", []) if isinstance(bookmaker, dict) else []
            encontrados: Dict[str, Dict[str, object]] = {}
            ganador_1x2: Dict[str, float] = {}
            cuota_1x = None
            for bet in bets if isinstance(bets, list) else []:
                if not isinstance(bet, dict):
                    continue
                nombre_apuesta = _normalizar_texto(bet.get("name"))
                if "double chance" in nombre_apuesta or "doble oportunidad" in nombre_apuesta:
                    for value in bet.get("values", []) if isinstance(bet.get("values"), list) else []:
                        if not isinstance(value, dict):
                            continue
                        etiqueta = _normalizar_texto(value.get("value")).replace(" ", "")
                        if etiqueta in {"1x", "homedraw", "home/draw", "homeordraw", "homeordraw"}:
                            try:
                                cuota_1x = float(value.get("odd"))
                            except (TypeError, ValueError):
                                pass
                if "match winner" in nombre_apuesta or nombre_apuesta in {"1x2", "fulltime result"}:
                    for value in bet.get("values", []) if isinstance(bet.get("values"), list) else []:
                        if not isinstance(value, dict):
                            continue
                        etiqueta = _normalizar_texto(value.get("value"))
                        lado = "home" if etiqueta in {"home", "1", "team 1"} else "draw" if etiqueta in {"draw", "x"} else "away" if etiqueta in {"away", "2", "team 2"} else None
                        if lado:
                            try:
                                ganador_1x2[lado] = float(value.get("odd"))
                            except (TypeError, ValueError):
                                pass
                tipo = _tipo_odds(bet.get("name"))
                linea_objetivo = _ODDS_LINEAS.get(tipo or "")
                if linea_objetivo is None:
                    continue
                for value in bet.get("values", []) if isinstance(bet.get("values"), list) else []:
                    if not isinstance(value, dict):
                        continue
                    linea = _linea_de_valor(value)
                    if linea is None or abs(linea - linea_objetivo) > 0.001:
                        continue
                    etiqueta = _normalizar_texto(value.get("value"))
                    lado = "over" if etiqueta.startswith(("over", "mas", "+")) else "under" if etiqueta.startswith(("under", "menos", "-")) else None
                    if lado is None:
                        continue
                    try:
                        odd = float(value.get("odd"))
                    except (TypeError, ValueError):
                        continue
                    if odd <= 1:
                        continue
                    encontrados.setdefault(tipo, {}).update({
                        lado: odd,
                        "api_market_id": bet.get("id"),
                        "api_market_name": str(bet.get("name") or ""),
                    })
            for tipo, lados in encontrados.items():
                if "over" not in lados or "under" not in lados:
                    continue
                over, under = lados["over"], lados["under"]
                p_over, p_under = 1.0 / over, 1.0 / under
                registro = {
                    "over": over,
                    "under": under,
                    "probabilidad_sin_margen": p_over / (p_over + p_under),
                    "source": nombre_casa or "API-Football odds",
                    "bookmaker_id": id_casa,
                    "bookmaker_name": nombre_casa or None,
                    "mercado_id": tipo,
                    "api_market_id": lados.get("api_market_id"),
                    "api_market_name": lados.get("api_market_name"),
                    "linea": _ODDS_LINEAS[tipo],
                    "periodo": None,
                    "reglas_liquidacion_verificadas": False,
                    "capturada_en": datetime.now(timezone.utc).isoformat(),
                }
                actual = por_mercado.get(tipo)
                # Prefer the best available Over price; fair probability remains from that same book.
                if actual is None or over > float(actual["over"]):
                    por_mercado[tipo] = registro
            if cuota_1x and cuota_1x > 1 and all(lado in ganador_1x2 and ganador_1x2[lado] > 1 for lado in ("home", "draw", "away")):
                probabilidades = {lado: 1.0 / odd for lado, odd in ganador_1x2.items()}
                suma = sum(probabilidades.values())
                registro_1x = {
                    "over": cuota_1x,
                    "probabilidad_sin_margen": (probabilidades["home"] + probabilidades["draw"]) / suma,
                    "source": nombre_casa or "API-Football odds",
                    "bookmaker_id": id_casa,
                    "bookmaker_name": nombre_casa or None,
                    "mercado_id": "doble_oportunidad_1x",
                    "api_market_id": None,
                    "api_market_name": "Double Chance",
                    "linea": None,
                    "periodo": None,
                    "reglas_liquidacion_verificadas": False,
                    "capturada_en": datetime.now(timezone.utc).isoformat(),
                }
                actual_1x = por_mercado.get("doble_oportunidad_1x")
                if actual_1x is None or cuota_1x > float(actual_1x["over"]):
                    por_mercado["doble_oportunidad_1x"] = registro_1x
    return por_mercado


def obtener_cuotas_fixture(fixture_id: object, force: bool = False) -> Dict[str, Dict[str, object]]:
    """Fetch pre-match odds at most once per fixture per documented three-hour interval."""
    _bloquear_api_preview()
    try:
        fixture = int(fixture_id)
    except (TypeError, ValueError):
        return {}
    ahora = time.monotonic()
    with _ODDS_LOCK:
        cache = _ODDS_CACHE.get(fixture)
        cache_ttl = ODDS_CACHE_SECONDS if cache and cache[2] else 60
        if cache and not force and ahora - cache[0] < cache_ttl:
            return cache[1]
    try:
        payload = _get_json_original("odds", {"fixture": fixture})
        odds = _parse_odds(payload)
        odds["_meta"] = {
            "capturada_en": datetime.now(timezone.utc).isoformat(),
            "api_ok": True,
        }
        with _ODDS_LOCK:
            _ODDS_CACHE[fixture] = (ahora, odds, True)
        return odds
    except OperationalError as error:
        if error.code.startswith("API_QUOTA_"):
            raise
        _safe_api_log("provider_failure", fixture, "odds", error)
        odds = {"_meta": {"capturada_en": datetime.now(timezone.utc).isoformat(), "api_ok": False}}
        with _ODDS_LOCK:
            _ODDS_CACHE[fixture] = (ahora, odds, False)
        return odds
    except Exception as error:
        _safe_api_log("provider_failure", fixture, "odds", error)
        odds = {
            "_meta": {
                "capturada_en": datetime.now(timezone.utc).isoformat(),
                "api_ok": False,
            }
        }
        with _ODDS_LOCK:
            # A transport/API error is retried after one minute; valid empty markets keep the 3h TTL.
            _ODDS_CACHE[fixture] = (ahora, odds, False)
        return odds


def _get_json_original(path: str, params: Dict[str, object]) -> Dict[str, object]:
    _bloquear_api_preview()
    url = "{}/{}?{}".format(API_BASE, path.lstrip("/"), urlencode(params))
    request_headers = _headers()
    reserve_api_request()
    request = Request(url, headers=request_headers)
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            status = response.getcode()
            body = response.read().decode("utf-8", errors="replace")
            record_response_headers(getattr(response, "headers", {}), status)
    except HTTPError as error:
        record_response_headers(getattr(error, "headers", {}), error.code)
        try:
            error.read()
        except Exception:
            pass
        if error.code == 429:
            code, retryable = "API_QUOTA_EXHAUSTED", False
        elif error.code in {401, 403}:
            code, retryable = "API_AUTH_INVALID", False
        elif error.code >= 500:
            code, retryable = "API_PROVIDER_5XX", True
        else:
            code, retryable = "API_PROVIDER_REJECTED", False
        raise OperationalError(
            "api_football", code, "API-Football devolvió HTTP {}".format(error.code),
            status_code=429 if error.code == 429 else 503,
            retryable=retryable, provider_status=error.code,
        ) from error
    except URLError as error:
        raise OperationalError(
            "api_football", "API_NETWORK_FAILURE", "No se pudo conectar con API-Football",
            retryable=True,
        ) from error
    except TimeoutError as error:
        raise OperationalError(
            "api_football", "API_TIMEOUT", "API-Football agotó el tiempo de espera",
            retryable=True,
        ) from error
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as error:
        raise OperationalError(
            "api_football", "API_INVALID_RESPONSE", "API-Football devolvió JSON inválido",
            retryable=False, provider_status=status,
        ) from error
    if payload.get("errors"):
        texto_error = json.dumps(payload.get("errors"), ensure_ascii=False).casefold()
        if any(palabra in texto_error for palabra in ("quota", "limit", "too many", "requests")):
            code, retryable = "API_QUOTA_EXHAUSTED", False
        elif any(palabra in texto_error for palabra in ("key", "authorization", "credential", "token")):
            code, retryable = "API_AUTH_INVALID", False
        else:
            code, retryable = "API_PROVIDER_REJECTED", False
        raise OperationalError(
            "api_football", code, "API-Football reportó un error de proveedor",
            retryable=retryable, provider_status=status,
        )
    return payload


def _stat_value(statistics: object, stat_type: str) -> Optional[int]:
    if not isinstance(statistics, list):
        return None
    for item in statistics:
        if not isinstance(item, dict) or str(item.get("type", "")).casefold() != stat_type.casefold():
            continue
        value = item.get("value")
        if value is None:
            return None
        try:
            return int(float(str(value).replace("%", "")))
        except (TypeError, ValueError):
            return None
    return None


def _sum_stat(responses: object, stat_type: str) -> Optional[int]:
    if not isinstance(responses, list) or len(responses) < 2:
        return None
    values = []
    for team in responses[:2]:
        if not isinstance(team, dict):
            return None
        value = _stat_value(team.get("statistics"), stat_type)
        if value is None:
            return None
        values.append(value)
    return sum(values)


def _stats_for_fixture(
    fixture_id: int, home_id: object = None, away_id: object = None,
    verify_players: bool = False,
) -> Dict[str, object]:
    ahora = time.monotonic()
    with _STATS_LOCK:
        cache = _STATS_CACHE.get(fixture_id)
        if cache and ahora - cache[0] < 60:
            calidad = cache[1].get("tarjetas_calidad", {}) if isinstance(cache[1], dict) else {}
            requiere_auditoria = (
                verify_players
                and isinstance(calidad, dict)
                and calidad.get("estado") in {"INCOMPLETO_SIN_CONSENSO", "CONFLICTO_NUMERICO"}
                and calidad.get("player_audit_attempted") is not True
            )
            if not requiere_auditoria:
                return dict(cache[1])
    payload = _get_json("fixtures/statistics", {"fixture": fixture_id})
    responses = payload.get("response", [])
    corners = _sum_stat(responses, "Corner Kicks")
    yellow_aggregate = _sum_stat(responses, "Yellow Cards")
    red_aggregate = _sum_stat(responses, "Red Cards")
    shots_on_target = _sum_stat(responses, "Shots on Goal")

    # Events are an audit signal for cards. They do not replace empty statistics.
    events_payload = None
    try:
        events_payload = _get_json("fixtures/events", {"fixture": fixture_id})
    except OperationalError as error:
        if error.code.startswith("API_QUOTA_"):
            raise
        _safe_api_log("provider_failure", fixture_id, "events", error)
    except Exception as error:
        _safe_api_log("provider_failure", fixture_id, "events", error)

    cards_audit = reconcile_cards(payload, None, events_payload, home_id, away_id)
    player_audit_error = None
    player_audit_attempted = False
    if verify_players and cards_audit["needs_player_audit"] and home_id is not None and away_id is not None:
        player_audit_attempted = True
        try:
            players_payload = _get_json("fixtures/players", {"fixture": fixture_id})
            cards_audit = reconcile_cards(payload, players_payload, events_payload, home_id, away_id)
        except OperationalError as error:
            if error.code.startswith("API_QUOTA_"):
                raise
            player_audit_error = error.code
            _safe_api_log("provider_failure", fixture_id, "player_card_audit", error)
        except Exception as error:
            player_audit_error = type(error).__name__
            _safe_api_log("provider_failure", fixture_id, "player_card_audit", error)
    yellow = cards_audit.get("yellow_total")
    red = cards_audit.get("red_total")
    cards = cards_audit.get("combined_total")
    mismatch = cards_audit.get("quality") == "CONFLICTO_NUMERICO"
    if mismatch:
        print(json.dumps({
            "event": "card_source_conflict",
            "dependency": "api_football",
            "fixture_id": fixture_id,
            "stage": "card_reconciliation",
            "yellow_status": cards_audit.get("yellow_status"),
            "red_status": cards_audit.get("red_status"),
            "correlation_id": correlation_id(),
        }, sort_keys=True))
    resultado = {
        "corners_total": corners,
        "tarjetas_total": cards,
        "tarjetas_amarillas_total": yellow,
        "tarjetas_rojas_total": red,
        "tarjetas_eventos_total": cards_audit.get("events_total"),
        "tarjetas_amarillas_agregadas": yellow_aggregate,
        "tarjetas_rojas_agregadas": red_aggregate,
        "tarjetas_calidad": {
            "estado": cards_audit.get("quality"),
            "amarillas": cards_audit.get("yellow_status"),
            "rojas": cards_audit.get("red_status"),
            "player_audit_attempted": player_audit_attempted,
            "player_audit_error": player_audit_error,
            "fuentes": [
                "estadisticas_agregadas",
                "eventos" if events_payload is not None else "eventos_no_disponibles",
                "jugadores" if player_audit_attempted and player_audit_error is None else "jugadores_no_consultados_o_no_disponibles",
            ],
            "amarillas_agregadas": yellow_aggregate,
            "rojas_agregadas": red_aggregate,
            "amarillas_jugadores": cards_audit.get("players_yellow_total"),
            "rojas_jugadores": cards_audit.get("players_red_total"),
            "tarjetas_eventos": cards_audit.get("events_total"),
        },
        "tarjetas_discrepancia": mismatch,
        "tiros_a_puerta_total": shots_on_target,
        "fuente_estadisticas": "API-Football",
    }
    with _STATS_LOCK:
        _STATS_CACHE[fixture_id] = (ahora, resultado)
    return dict(resultado)


def _fixture_to_result(fixture_row: Dict[str, object]) -> Optional[Dict[str, object]]:
    fixture = fixture_row.get("fixture", {})
    teams = fixture_row.get("teams", {})
    goals = fixture_row.get("goals", {})
    league = fixture_row.get("league", {})
    if not isinstance(fixture, dict) or not isinstance(teams, dict):
        return None
    home = teams.get("home", {})
    away = teams.get("away", {})
    status = fixture.get("status", {})
    if not isinstance(home, dict) or not isinstance(away, dict) or not isinstance(status, dict):
        return None
    short = str(status.get("short", "")).upper()
    if short in FINAL_STATUSES:
        state, state_text = "finalizado", "Finalizado"
    elif short in LIVE_STATUSES:
        state = "en_juego"
        elapsed = status.get("elapsed")
        state_text = "Descanso" if short == "HT" else "EN VIVO{}".format(" {}'".format(elapsed) if elapsed is not None else "")
    elif short in CANCEL_STATUSES:
        state = "cancelado" if short in {"CANC", "PST", "WO"} else "suspendido"
        state_text = "Cancelado" if state == "cancelado" else "Suspendido"
    else:
        state, state_text = "pendiente", "Programado"
    home_goals = goals.get("home") if isinstance(goals, dict) else None
    away_goals = goals.get("away") if isinstance(goals, dict) else None
    result: Dict[str, object] = {
        "fixture_id": fixture.get("id"),
        "local": str(home.get("name", "")),
        "visitante": str(away.get("name", "")),
        "local_id": home.get("id"),
        "visitante_id": away.get("id"),
        "liga": str(league.get("name", "Colombia Primera A")) if isinstance(league, dict) else "Colombia Primera A",
        "estado": state,
        "estado_corto": short,
        "estado_texto": state_text,
        "minuto": status.get("elapsed"),
        "marcador_local": home_goals,
        "marcador_visitante": away_goals,
        "hora_inicio": str(fixture.get("date", ""))[11:16] or None,
        "fuente": "API-Football",
    }
    if isinstance(fixture.get("id"), int) and state in {"en_juego", "finalizado"}:
        try:
            result.update(_stats_for_fixture(
                fixture["id"], home.get("id"), away.get("id"),
                verify_players=state == "finalizado",
            ))
        except OperationalError as error:
            if error.code.startswith("API_QUOTA_"):
                raise
            result.update({
                "corners_total": None,
                "tarjetas_total": None,
                "tarjetas_amarillas_total": None,
                "tarjetas_rojas_total": None,
                "tiros_a_puerta_total": None,
                "error_estadisticas_code": error.code,
                "fuente_estadisticas": "API-Football",
            })
        except Exception as error:
            result.update({
                "corners_total": None,
                "tarjetas_total": None,
                "tarjetas_amarillas_total": None,
                "tarjetas_rojas_total": None,
                "tiros_a_puerta_total": None,
                "error_estadisticas_code": type(error).__name__,
                "fuente_estadisticas": "API-Football",
            })
            _safe_api_log("provider_failure", fixture.get("id"), "statistics", error)
    result["consultado_en"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return result


def obtener_resultados_partidos(partidos: Sequence[Dict[str, object]]) -> List[Dict[str, object]]:
    """Fetch each requested fixture by team IDs and its calendar date."""
    _bloquear_api_preview()
    results: List[Dict[str, object]] = []
    fixture_ids = set()
    requests_cache: Dict[tuple, List[object]] = {}
    for partido in partidos:
        fixture_id = partido.get("fixture_id")
        if fixture_id is not None:
            try:
                resultado_por_id = obtener_resultado_por_fixture_id(fixture_id)
            except OperationalError as error:
                if error.code.startswith("API_QUOTA_"):
                    raise
                resultado_por_id = None
                _safe_api_log("fixture_id_lookup_failed", fixture_id, "fixture_id", error)
            if resultado_por_id is not None:
                requested_ids = {str(partido.get("local_id")), str(partido.get("visitante_id"))}
                response_ids = {str(resultado_por_id.get("local_id")), str(resultado_por_id.get("visitante_id"))}
                if None not in {partido.get("local_id"), partido.get("visitante_id")} and requested_ids != response_ids:
                    _safe_api_log("fixture_identity_conflict", fixture_id, "fixture_id")
                else:
                    if fixture_id not in fixture_ids:
                        results.append(resultado_por_id)
                        fixture_ids.add(fixture_id)
                    continue
        fecha = str(partido.get("fecha", "")).split("T", 1)[0]
        season = partido.get("season")
        if season is None:
            season = fecha[:4] if len(fecha) >= 4 else None
        local_id = partido.get("local_id")
        visitante_id = partido.get("visitante_id")
        if not fecha or season is None or local_id is None or visitante_id is None:
            continue
        try:
            date.fromisoformat(fecha)
        except (TypeError, ValueError):
            print("Fecha de partido inválida para API-Football: {!r}".format(fecha))
            continue
        try:
            season = int(season)
        except (TypeError, ValueError):
            print("Temporada inválida para API-Football: {!r}".format(season))
            continue
        requested_ids = {str(local_id), str(visitante_id)}
        fixture_rows = []
        for team_id in requested_ids:
            cache_key = (team_id, fecha, season)
            if cache_key not in requests_cache:
                try:
                    payload = _get_json(
                        "fixtures", {"team": team_id, "date": fecha, "season": season}
                    )
                    response = payload.get("response", [])
                    requests_cache[cache_key] = response if isinstance(response, list) else []
                except OperationalError as error:
                    if error.code.startswith("API_QUOTA_"):
                        raise
                    _safe_api_log("team_date_lookup_failed", partido.get("fixture_id"), "team_date", error)
                    requests_cache[cache_key] = []
                except Exception as error:
                    _safe_api_log("team_date_lookup_failed", partido.get("fixture_id"), "team_date", error)
                    # Keep processing the other fixtures so one failed lookup cannot blank the full slate.
                    requests_cache[cache_key] = []
            fixture_rows.extend(requests_cache[cache_key])

        seen_rows = set()
        for row in fixture_rows:
            if not isinstance(row, dict):
                continue
            fixture = row.get("fixture", {})
            teams = row.get("teams", {})
            home = teams.get("home", {}) if isinstance(teams, dict) else {}
            away = teams.get("away", {}) if isinstance(teams, dict) else {}
            if not isinstance(home, dict) or not isinstance(away, dict):
                continue
            if {str(home.get("id")), str(away.get("id"))} != requested_ids:
                continue
            fixture_id = fixture.get("id") if isinstance(fixture, dict) else None
            if fixture_id in fixture_ids or fixture_id in seen_rows:
                continue
            result = _fixture_to_result(row)
            if result is not None:
                results.append(result)
                seen_rows.add(fixture_id)
                fixture_ids.add(fixture_id)
    return results


def obtener_resultado_por_fixture_id(fixture_id: object) -> Optional[Dict[str, object]]:
    """Refresh one fixture by its stable API ID, independent of date/team matching."""
    _bloquear_api_preview()
    try:
        fixture_id_int = int(fixture_id)
    except (TypeError, ValueError):
        return None
    ahora = time.monotonic()
    with _FIXTURE_LOCK:
        cache = _FIXTURE_CACHE.get(fixture_id_int)
        if cache and ahora - cache[0] < 15:
            return dict(cache[1])
    payload = _get_json("fixtures", {"id": fixture_id_int})
    response = payload.get("response", [])
    for row in response if isinstance(response, list) else []:
        if not isinstance(row, dict):
            continue
        fixture = row.get("fixture", {})
        if not isinstance(fixture, dict) or str(fixture.get("id")) != str(fixture_id_int):
            continue
        resultado = _fixture_to_result(row)
        if resultado is not None:
            with _FIXTURE_LOCK:
                _FIXTURE_CACHE[fixture_id_int] = (ahora, resultado)
            return dict(resultado)
    return None


def buscar_resultado_por_ids(
    local_id: object,
    visitante_id: object,
    resultados: Sequence[Dict[str, object]],
) -> Optional[Dict[str, object]]:
    """Match an API result using team IDs only; display names are not identifiers."""
    requested_ids = {str(local_id), str(visitante_id)}
    for result in resultados:
        result_ids = {str(result.get("local_id", "")), str(result.get("visitante_id", ""))}
        if result_ids == requested_ids:
            return result
    return None


def _get_json(endpoint, params=None):
    """Call API-Football once per endpoint/parameters inside the cache window.

    The former UTC workaround queried both the requested date and the next date
    on every read. The API already accepts the requested timezone, so that
    doubled the daily fixture-list cost without being needed for the board.
    """
    _bloquear_api_preview()
    parametros = params or {}
    ttl = _response_cache_ttl(endpoint, parametros)
    if ttl <= 0:
        return _get_json_original(endpoint, parametros)

    key = (endpoint, tuple(sorted((str(k), str(v)) for k, v in parametros.items())))
    ahora = time.monotonic()
    with _API_RESPONSE_LOCK:
        cache = _API_RESPONSE_CACHE.get(key)
        if cache and ahora - cache[0] < ttl:
            return json.loads(json.dumps(cache[1]))
    payload = _get_json_original(endpoint, parametros)
    with _API_RESPONSE_LOCK:
        _API_RESPONSE_CACHE[key] = (ahora, payload)
        # Keep the in-process cache bounded in a long-running local server.
        if len(_API_RESPONSE_CACHE) > 2000:
            expirados = [
                cache_key for cache_key, (guardado, _) in _API_RESPONSE_CACHE.items()
                if ahora - guardado >= 600
            ]
            for cache_key in expirados:
                _API_RESPONSE_CACHE.pop(cache_key, None)
    return json.loads(json.dumps(payload))
