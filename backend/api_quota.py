from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, Optional, Tuple

if __package__:
    from .operation_errors import OperationalError
    from .preview_mode import is_vercel_preview
else:
    from operation_errors import OperationalError
    from preview_mode import is_vercel_preview


QUOTA_BLOB_PATH = "edge-latam/api_quota_state.json"
_PROCESS: ContextVar[str] = ContextVar("edge_api_process", default="api_other")
_MEMORY_LOCK = threading.RLock()
_MEMORY_STATE: Dict[str, object] = {}


@contextmanager
def api_process(name: str) -> Iterator[None]:
    token = _PROCESS.set(name or "api_other")
    try:
        yield
    finally:
        _PROCESS.reset(token)


def _limit(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(1, value)


def _daily_limit() -> int:
    return _limit("API_FOOTBALL_DAILY_LIMIT", 7500)


def _minute_limit() -> int:
    return _limit("API_FOOTBALL_MINUTE_LIMIT", 300)


def _suspend_percent() -> int:
    return min(99, max(1, _limit("API_FOOTBALL_SUSPEND_PERCENT", 90)))


def _thresholds() -> Tuple[int, ...]:
    raw = os.environ.get("API_FOOTBALL_ALERT_PERCENTAGES", "60,80,90")
    values = set()
    for item in raw.split(","):
        try:
            value = int(item.strip())
        except (TypeError, ValueError):
            continue
        if 1 <= value <= 100:
            values.add(value)
    return tuple(sorted(values or {60, 80, 90}))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _blank_state(now: Optional[datetime] = None) -> Dict[str, object]:
    current = now or _utc_now()
    return {
        "date_utc": current.date().isoformat(),
        "minute_epoch": int(current.timestamp()) // 60,
        "daily_reserved": 0,
        "minute_reserved": 0,
        "process_counts": {},
        "alerts_sent": [],
        "provider_daily_limit": None,
        "provider_daily_remaining": None,
        "provider_minute_limit": None,
        "provider_minute_remaining": None,
        "provider_headers_at": None,
        "blocked_until": None,
        "block_reason": None,
    }


def _fresh_state(state: object, now: Optional[datetime] = None) -> Dict[str, object]:
    current = now or _utc_now()
    day = current.date().isoformat()
    minute = int(current.timestamp()) // 60
    if not isinstance(state, dict) or state.get("date_utc") != day:
        return _blank_state(current)
    result = dict(state)
    if result.get("minute_epoch") != minute:
        result["minute_epoch"] = minute
        result["minute_reserved"] = 0
        result["provider_minute_limit"] = None
        result["provider_minute_remaining"] = None
    if not isinstance(result.get("process_counts"), dict):
        result["process_counts"] = {}
    if not isinstance(result.get("alerts_sent"), list):
        result["alerts_sent"] = []
    return result


def _header_values(headers: object) -> Dict[str, Optional[int]]:
    values = {}
    try:
        pairs = list(headers.items())
    except (AttributeError, TypeError):
        pairs = []
    normalized = {str(key).casefold(): str(value).strip() for key, value in pairs}
    aliases = {
        "daily_limit": ("x-ratelimit-requests-limit", "x-ratelimit-requests-limit"),
        "daily_remaining": ("x-ratelimit-requests-remaining", "x-ratelimit-requests-remaining"),
        "minute_limit": ("x-ratelimit-limit", "x-ratelimit-limit"),
        "minute_remaining": ("x-ratelimit-remaining", "x-ratelimit-remaining"),
    }
    for name, (primary, alternate) in aliases.items():
        raw = normalized.get(primary) or normalized.get(alternate)
        try:
            values[name] = max(0, int(raw)) if raw is not None else None
        except (TypeError, ValueError):
            values[name] = None
    return values


def _effective_limit(configured: int, provider: object) -> int:
    try:
        actual = int(provider)
    except (TypeError, ValueError):
        return configured
    return min(configured, actual) if actual > 0 else configured


def _usage(state: Dict[str, object], period: str) -> Tuple[int, int]:
    if period == "daily":
        limit = _effective_limit(_daily_limit(), state.get("provider_daily_limit"))
        reserved = int(state.get("daily_reserved") or 0)
        provider_limit = state.get("provider_daily_limit")
        provider_remaining = state.get("provider_daily_remaining")
    else:
        limit = _effective_limit(_minute_limit(), state.get("provider_minute_limit"))
        reserved = int(state.get("minute_reserved") or 0)
        provider_limit = state.get("provider_minute_limit")
        provider_remaining = state.get("provider_minute_remaining")
    observed = 0
    try:
        if provider_limit is not None and provider_remaining is not None:
            observed = max(0, int(provider_limit) - int(provider_remaining))
    except (TypeError, ValueError):
        observed = 0
    return max(reserved, observed), max(1, limit)


def _quota_error(period: str, used: int, limit: int, reason: str = "") -> OperationalError:
    detail = "API-Football suspendida al alcanzar el umbral de cuota {}".format(period)
    if reason:
        detail = "{} ({})".format(detail, reason)
    return OperationalError(
        "api_quota", "API_QUOTA_SUSPENDED", detail,
        status_code=429, retryable=False,
    )


def _emit_alerts(state: Dict[str, object], now: datetime) -> list:
    sent = set(str(item) for item in state.get("alerts_sent", []))
    new_alerts = []
    minute_epoch = int(now.timestamp()) // 60
    for period in ("daily", "minute"):
        used, limit = _usage(state, period)
        percentage = used * 100.0 / limit
        for threshold in _thresholds():
            if percentage < threshold:
                continue
            marker = "{}:{}:{}".format(period, minute_epoch if period == "minute" else state.get("date_utc"), threshold)
            if marker in sent:
                continue
            sent.add(marker)
            new_alerts.append({
                "event": "api_quota_alert",
                "period": period,
                "threshold_percent": threshold,
                "used": used,
                "limit": limit,
                "process": _PROCESS.get(),
            })
    state["alerts_sent"] = sorted(sent)
    return new_alerts


def _blob_parts() -> Tuple[object, object]:
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_STORAGE_DISABLED",
            "La coordinación de cuota en Blob está deshabilitada en Preview", retryable=False,
        )
    if __package__:
        from . import historico_storage as storage
    else:
        import historico_storage as storage
    if not storage._blob_configured():
        if os.environ.get("VERCEL", "").casefold() == "1":
            raise OperationalError(
                "api_quota", "API_QUOTA_COORDINATION_UNAVAILABLE",
                "No hay almacenamiento compartido para coordinar la cuota", retryable=False,
            )
        return None, None
    # In production, reads must go through the Node SDK's documented
    # useCache:false option. Keep the Python client only for local tests/dev.
    if os.environ.get("VERCEL", "").casefold() == "1":
        return storage, None
    return storage, storage._blob_client()


def _read_blob(storage: object, blob: object) -> Tuple[Dict[str, object], Optional[str]]:
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_STORAGE_DISABLED",
            "La coordinación de cuota está deshabilitada en Preview", retryable=False,
        )
    missing_error = getattr(blob, "BlobNotFoundError", FileNotFoundError) if blob is not None else FileNotFoundError
    try:
        if blob is None:
            raw, etag = storage.read_blob_consistently(QUOTA_BLOB_PATH)
            if raw is None:
                return {}, None
        else:
            result = blob.get_blob(QUOTA_BLOB_PATH, access="private")
            raw, etag = result.body, getattr(getattr(result, "metadata", None), "etag", None)
    except missing_error:
        return {}, None
    except Exception as error:
        if getattr(error, "code", None) == "STORAGE_READ_INCONSISTENT":
            raise OperationalError(
                "api_quota", "API_QUOTA_STATE_READ_INCONSISTENT",
                "El contador compartido cambió durante la lectura; no se reservó cuota", retryable=True,
            ) from error
        raise OperationalError(
            "api_quota", "API_QUOTA_STATE_READ_FAILED",
            "No se pudo leer el contador compartido de cuota", retryable=True,
        ) from error
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (AttributeError, UnicodeError, json.JSONDecodeError) as error:
        raise OperationalError(
            "api_quota", "API_QUOTA_STATE_INVALID",
            "El contador compartido de cuota no es válido", retryable=False,
        ) from error
    if not isinstance(payload, dict):
        raise OperationalError(
            "api_quota", "API_QUOTA_STATE_INVALID",
            "El contador compartido de cuota no es válido", retryable=False,
        )
    return payload, etag


def _write_blob(blob: object, state: Dict[str, object], etag: Optional[str]) -> bool:
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_STORAGE_DISABLED",
            "La coordinación de cuota está deshabilitada en Preview", retryable=False,
        )
    data = json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")
    try:
        if __package__:
            from .historico_storage import write_blob_conditionally
        else:
            from historico_storage import write_blob_conditionally
        return write_blob_conditionally(QUOTA_BLOB_PATH, data, etag)
    except Exception as error:
        raise OperationalError(
            "api_quota", "API_QUOTA_STATE_WRITE_FAILED",
            "No se pudo guardar el contador compartido de cuota", retryable=True,
        ) from error


def _mutate(operation) -> object:
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_STORAGE_DISABLED",
            "La coordinación de cuota está deshabilitada en Preview", retryable=False,
        )
    storage, blob = _blob_parts()
    now = _utc_now()
    if storage is None:
        with _MEMORY_LOCK:
            state = _fresh_state(_MEMORY_STATE, now)
            result, alerts = operation(state, now)
            _MEMORY_STATE.clear()
            _MEMORY_STATE.update(state)
        _print_alerts(alerts)
        return result

    for attempt in range(6):
        state_raw, etag = _read_blob(storage, blob)
        state = _fresh_state(state_raw, now)
        result, alerts = operation(state, now)
        if _write_blob(blob, state, etag):
            _print_alerts(alerts)
            return result
        print(json.dumps({
            "event": "api_quota_cas_conflict",
            "dependency": "vercel_blob",
            "code": "API_QUOTA_STATE_ETAG_CONFLICT",
            "stage": "quota_mutation",
            "attempt": attempt + 1,
            "max_attempts": 6,
        }, sort_keys=True))
        time.sleep(min(0.01 * (attempt + 1), 0.05))
    raise OperationalError(
        "api_quota", "API_QUOTA_STATE_CONFLICT",
        "No se pudo coordinar el contador de cuota entre instancias", retryable=True,
    )


def _print_alerts(alerts: list) -> None:
    for alert in alerts:
        print(json.dumps(alert, ensure_ascii=False, sort_keys=True))


def reserve_api_request(process: Optional[str] = None) -> None:
    """Atomically reserve one provider request; production requires shared Blob state."""
    if is_vercel_preview():
        raise OperationalError(
            "api_quota", "API_QUOTA_PREVIEW_DISABLED",
            "Las consultas de API-Football están deshabilitadas en Vercel Preview",
            status_code=503, retryable=False,
        )
    process_name = process or _PROCESS.get()

    def reserve(state: Dict[str, object], now: datetime):
        blocked_until = state.get("blocked_until")
        if blocked_until:
            try:
                blocked = datetime.fromisoformat(str(blocked_until).replace("Z", "+00:00"))
                if blocked.tzinfo is None:
                    blocked = blocked.replace(tzinfo=timezone.utc)
                if blocked > now:
                    raise _quota_error("cooldown", 0, 1, str(state.get("block_reason") or "429"))
            except ValueError:
                pass
            state["blocked_until"] = None
            state["block_reason"] = None

        percent = _suspend_percent()
        for period in ("daily", "minute"):
            used, limit = _usage(state, period)
            ceiling = max(1, int(limit * percent / 100))
            if used >= ceiling:
                raise _quota_error(period, used, limit)
        state["daily_reserved"] = int(state.get("daily_reserved") or 0) + 1
        state["minute_reserved"] = int(state.get("minute_reserved") or 0) + 1
        counts = dict(state.get("process_counts", {}))
        counts[process_name] = int(counts.get(process_name, 0)) + 1
        state["process_counts"] = counts
        alerts = _emit_alerts(state, now)
        return None, alerts

    _mutate(reserve)


def record_response_headers(headers: object, status_code: Optional[int] = None, process: Optional[str] = None) -> None:
    """Persist provider quota headers and apply a shared cooldown after HTTP 429."""
    if is_vercel_preview():
        raise OperationalError(
            "preview", "PREVIEW_STORAGE_DISABLED",
            "El registro de cuota está deshabilitado en Preview", retryable=False,
        )
    parsed = _header_values(headers)
    process_name = process or _PROCESS.get()

    def update(state: Dict[str, object], now: datetime):
        for source, target in (
            ("daily_limit", "provider_daily_limit"),
            ("daily_remaining", "provider_daily_remaining"),
            ("minute_limit", "provider_minute_limit"),
            ("minute_remaining", "provider_minute_remaining"),
        ):
            if parsed.get(source) is not None:
                state[target] = parsed[source]
        state["provider_headers_at"] = now.isoformat()
        state["last_response_process"] = process_name
        if status_code == 429:
            daily_left = parsed.get("daily_remaining")
            minute_left = parsed.get("minute_remaining")
            if daily_left == 0:
                blocked_until = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), timezone.utc)
                reason = "daily_429"
            elif minute_left == 0:
                blocked_until = datetime.fromtimestamp((int(now.timestamp()) // 60 + 1) * 60, timezone.utc)
                reason = "minute_429"
            else:
                seconds = _limit("API_FOOTBALL_429_COOLDOWN_SECONDS", 60)
                blocked_until = now + timedelta(seconds=seconds)
                reason = "429_cooldown"
            state["blocked_until"] = blocked_until.isoformat()
            state["block_reason"] = reason
        return None, _emit_alerts(state, now)

    _mutate(update)


def reset_memory_state_for_tests() -> None:
    with _MEMORY_LOCK:
        _MEMORY_STATE.clear()
