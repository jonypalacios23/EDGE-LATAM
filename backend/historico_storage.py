from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

if __package__:
    from .preview_mode import is_vercel_preview
else:
    from preview_mode import is_vercel_preview


ROOT = Path(__file__).resolve().parent
BLOB_PATH = "edge-latam/historico_partidos.json"
INTERNAL_BLOB_BRIDGE_URL = "https://edge-latam.vercel.app/api/blob-write"
INTERNAL_BLOB_READ_BRIDGE_URL = "https://edge-latam.vercel.app/api/blob-read"
ALLOWED_BLOB_PATHS = {BLOB_PATH, "edge-latam/api_quota_state.json"}
MAX_BLOB_READ_BYTES = 4 * 1024 * 1024
_LOCK = threading.RLock()


def _storage_log(event: str, code: str, stage: str, status: Optional[int] = None) -> None:
    """Emit safe structured diagnostics; never include body, credentials, or ETags."""
    entry = {
        "event": event,
        "dependency": "vercel_blob",
        "code": code,
        "stage": stage,
        "correlation_id": uuid.uuid4().hex,
    }
    if status is not None:
        entry["http_status"] = status
    print(json.dumps(entry, ensure_ascii=False, sort_keys=True))


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Do not forward the internal CRON bearer token to a redirect target."""

    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


class HistoryStorageError(RuntimeError):
    """Base class for safe, identifiable history storage failures."""

    code = "STORAGE_ERROR"
    dependency = "vercel_blob"


class HistoryReadError(HistoryStorageError):
    code = "STORAGE_READ_FAILED"


class HistoryWriteError(HistoryStorageError):
    code = "STORAGE_WRITE_FAILED"


class HistoryConflictError(HistoryStorageError):
    code = "STORAGE_ETAG_CONFLICT"


class HistoryConfigurationError(HistoryStorageError):
    code = "CONFIG_BLOB_TOKEN_MISSING"
    dependency = "configuration"


class PreviewStorageAccessError(HistoryStorageError):
    code = "PREVIEW_STORAGE_DISABLED"
    dependency = "preview"


def _load_root_env() -> None:
    """Load storage credentials from the local root .env without overriding exports."""
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede cargar credenciales de almacenamiento")
    env_path = ROOT.parent / ".env"
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("export "):
            entry = entry[len("export "):].strip()
        name, separator, value = entry.partition("=")
        if not separator or name.strip() not in {
            "BLOB_READ_WRITE_TOKEN", "BLOB_STORE_ID", "VERCEL_OIDC_TOKEN", "EDGE_ADMIN_TOKEN",
        }:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(name.strip(), value)


def _blob_configured() -> bool:
    if is_vercel_preview():
        return False
    _load_root_env()
    return bool(
        os.environ.get("BLOB_READ_WRITE_TOKEN")
        or (os.environ.get("BLOB_STORE_ID") and os.environ.get("VERCEL_OIDC_TOKEN"))
    )


def _serverless_without_blob() -> bool:
    return os.environ.get("VERCEL", "").casefold() == "1" and not _blob_configured()


def _blob_client():
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede inicializar clientes Blob")
    try:
        from vercel.blob import sync as blob
    except ImportError as error:
        raise RuntimeError("Vercel Blob necesita Python 3.10+ y el paquete vercel-blob") from error
    return blob


def write_blob_conditionally(pathname: str, data: bytes, expected_etag: Optional[str]) -> bool:
    """Write through the Node Blob adapter, which supports Vercel's If-Match.

    The Python Blob SDK currently has no conditional ``put_blob`` operation.
    The internal adapter accepts only the two application-owned private blobs
    and requires CRON_SECRET, so no browser-facing credential is introduced.
    A missing ETag remains create-only in the adapter.
    """
    vercel_environment = os.environ.get("VERCEL_ENV", "")
    if vercel_environment != "production":
        if is_vercel_preview():
            raise PreviewStorageAccessError("Preview no puede escribir almacenamiento")
        raise HistoryConfigurationError("El adaptador de Blob solo está disponible en producción")
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede escribir almacenamiento")
    if pathname not in ALLOWED_BLOB_PATHS:
        raise HistoryConfigurationError("Ruta de Blob no autorizada")
    cron_secret = os.environ.get("CRON_SECRET", "")
    if os.environ.get("VERCEL", "").casefold() != "1" or not cron_secret:
        raise HistoryConfigurationError("No está disponible el adaptador condicional de Blob")
    headers = {
        "Authorization": "Bearer " + cron_secret,
        "Content-Type": "application/octet-stream",
        "X-Edge-Blob-Path": pathname,
    }
    if expected_etag:
        headers["If-Match"] = expected_etag
    request = urllib.request.Request(INTERNAL_BLOB_BRIDGE_URL, data=data, headers=headers, method="POST")
    try:
        opener = urllib.request.build_opener(_RejectRedirects())
        with opener.open(request, timeout=12) as response:
            if response.status not in {200, 201, 204}:
                _storage_log("blob_write_failed", "BLOB_WRITE_UNEXPECTED_STATUS", "conditional_write", response.status)
                raise HistoryWriteError("El adaptador condicional de Blob rechazó la escritura")
            _storage_log("blob_write_succeeded", "BLOB_WRITE_OK", "conditional_write", response.status)
            return True
    except urllib.error.HTTPError as error:
        if error.code in {409, 412}:
            _storage_log("blob_write_conflict", "BLOB_WRITE_ETAG_CONFLICT", "conditional_write", error.code)
            return False
        _storage_log("blob_write_failed", "BLOB_WRITE_PROVIDER_FAILED", "conditional_write", error.code)
        raise HistoryWriteError("No se pudo guardar el objeto en Blob") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        _storage_log("blob_write_failed", "BLOB_WRITE_TRANSPORT_FAILED", "conditional_write")
        raise HistoryWriteError("No se pudo contactar el adaptador condicional de Blob") from error


def read_blob_consistently(pathname: str) -> Tuple[Optional[bytes], Optional[str]]:
    """Read an allowlisted private blob from origin in Vercel production.

    The Python SDK does not expose Vercel Blob's cache bypass. Production reads
    therefore use the authenticated Node SDK bridge (`useCache: false`). Local
    development retains the Python SDK path, which is never used by Preview.
    """
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede leer almacenamiento de producción")
    if pathname not in ALLOWED_BLOB_PATHS:
        raise HistoryConfigurationError("Ruta de Blob no autorizada")
    if os.environ.get("VERCEL", "").casefold() == "1":
        if os.environ.get("VERCEL_ENV") != "production":
            raise PreviewStorageAccessError("La lectura de Blob está bloqueada fuera de producción")
        cron_secret = os.environ.get("CRON_SECRET", "")
        if not cron_secret:
            raise HistoryConfigurationError("No está disponible la autorización del adaptador de Blob")
        headers = {
            "Authorization": "Bearer " + cron_secret,
            "X-Edge-Blob-Path": pathname,
            "Cache-Control": "no-store",
            "Content-Length": "0",
        }
        request = urllib.request.Request(INTERNAL_BLOB_READ_BRIDGE_URL, data=b"", headers=headers, method="POST")
        try:
            opener = urllib.request.build_opener(_RejectRedirects())
            with opener.open(request, timeout=12) as response:
                if response.status != 200:
                    _storage_log("blob_read_failed", "BLOB_READ_UNEXPECTED_STATUS", "origin_read", response.status)
                    raise HistoryReadError("El adaptador de lectura de Blob devolvió un estado inesperado")
                body = response.read(MAX_BLOB_READ_BYTES + 1)
                etag = response.headers.get("ETag")
                if len(body) > MAX_BLOB_READ_BYTES or not etag:
                    _storage_log("blob_read_failed", "BLOB_READ_RESPONSE_INVALID", "origin_read", response.status)
                    raise HistoryReadError("La respuesta de lectura de Blob no es válida")
                _storage_log("blob_read_succeeded", "BLOB_READ_ORIGIN_OK", "origin_read", response.status)
                return body, etag
        except urllib.error.HTTPError as error:
            if error.code == 404:
                # Only the bridge's typed not-found response means absence. Any
                # other 404 is treated as a route/configuration failure.
                try:
                    payload = json.loads(error.read(2048).decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError):
                    payload = {}
                if isinstance(payload, dict) and payload.get("code") == "BLOB_READ_NOT_FOUND":
                    _storage_log("blob_read_absent", "BLOB_READ_NOT_FOUND", "origin_read", 404)
                    return None, None
            _storage_log("blob_read_failed", "BLOB_READ_PROVIDER_FAILED", "origin_read", error.code)
            raise HistoryReadError("No se pudo leer el objeto privado de Blob") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            _storage_log("blob_read_failed", "BLOB_READ_TRANSPORT_FAILED", "origin_read")
            raise HistoryReadError("No se pudo contactar el adaptador de lectura de Blob") from error

    blob = _blob_client()
    try:
        result = blob.get_blob(pathname, access="private")
        return result.body, result.metadata.etag
    except getattr(blob, "BlobNotFoundError", FileNotFoundError):
        return None, None
    except Exception as error:
        _storage_log("blob_read_failed", "BLOB_READ_SDK_FAILED", "local_sdk")
        raise HistoryReadError("No se pudo leer el objeto privado de Blob") from error


def _read_local(local_path: Optional[Path]) -> Tuple[Dict[str, object], Optional[str]]:
    path = local_path or ROOT / "historico_partidos.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        payload = {"partidos": []}
    except (OSError, UnicodeError) as error:
        raise HistoryReadError("No se pudo leer el histórico local") from error
    else:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise HistoryReadError("El histórico local no contiene JSON válido") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("partidos"), list):
        raise HistoryReadError("El histórico local no tiene el formato esperado")
    return payload, None


def read_history(local_path: Optional[Path] = None) -> Tuple[Dict[str, object], Optional[str]]:
    """Read history without bootstrapping or writing when a Blob is absent."""
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede leer almacenamiento de producción")
    if not _blob_configured():
        if _serverless_without_blob():
            raise HistoryConfigurationError("Vercel Blob no está configurado en runtime")
        return _read_local(local_path)
    with _LOCK:
        body, etag = read_blob_consistently(BLOB_PATH)
        if body is None:
            # Absence may use the local seed as merge input, but reading never
            # bootstraps or writes. The next writer must still create-only.
            return _read_local(local_path)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise HistoryReadError("El histórico de Blob no contiene JSON válido") from error
        if not isinstance(payload, dict) or not isinstance(payload.get("partidos"), list):
            raise HistoryReadError("El histórico de Blob no tiene el formato esperado")
        return payload, etag


def write_history(
    payload: Dict[str, object],
    local_path: Optional[Path] = None,
    expected_etag: Optional[str] = None,
    creating: bool = False,
) -> None:
    """Persist the snapshot in Blob with conditional writes; local JSON is dev fallback."""
    if is_vercel_preview():
        raise PreviewStorageAccessError("Preview no puede escribir almacenamiento")
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if _blob_configured():
        with _LOCK:
            if not write_blob_conditionally(BLOB_PATH, data, expected_etag):
                raise HistoryConflictError("Conflicto de versión al guardar histórico")
        return

    if _serverless_without_blob():
        raise HistoryConfigurationError("Vercel Blob no está configurado en runtime")

    path = local_path or ROOT / "historico_partidos.json"
    temporal = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _LOCK:
            temporal.write_bytes(data)
            temporal.replace(path)
    except OSError as error:
        raise HistoryWriteError("No se pudo guardar el histórico local") from error
