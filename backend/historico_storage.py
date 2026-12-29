from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Tuple

if __package__:
    from .preview_mode import is_vercel_preview
else:
    from preview_mode import is_vercel_preview


ROOT = Path(__file__).resolve().parent
BLOB_PATH = "edge-latam/historico_partidos.json"
INTERNAL_BLOB_BRIDGE_URL = "https://edge-latam.vercel.app/api/blob-write"
_LOCK = threading.RLock()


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
    if pathname not in {BLOB_PATH, "edge-latam/api_quota_state.json"}:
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
                raise HistoryWriteError("El adaptador condicional de Blob rechazó la escritura")
            return True
    except urllib.error.HTTPError as error:
        if error.code in {409, 412}:
            return False
        raise HistoryWriteError("No se pudo guardar el objeto en Blob") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise HistoryWriteError("No se pudo contactar el adaptador condicional de Blob") from error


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
        blob = _blob_client()
        try:
            result = blob.get_blob(BLOB_PATH, access="private")
            try:
                payload = json.loads(result.body.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise HistoryReadError("El histórico de Blob no contiene JSON válido") from error
            if not isinstance(payload, dict) or not isinstance(payload.get("partidos"), list):
                raise HistoryReadError("El histórico de Blob no tiene el formato esperado")
            return payload, result.metadata.etag
        except getattr(blob, "BlobNotFoundError", FileNotFoundError):
            # Absence may use the local seed as merge input, but reading never
            # bootstraps or writes. The next writer must still create-only.
            return _read_local(local_path)
        except HistoryStorageError:
            raise
        except Exception as error:
            raise HistoryReadError("No se pudo leer el histórico de Blob") from error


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
