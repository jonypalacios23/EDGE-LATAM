"""Fail-closed Preview isolation and immutable synthetic demo data."""

from __future__ import annotations

import copy
import html
import json
import os
from pathlib import Path
from typing import Dict, Optional


DATASET_PATH = Path(__file__).resolve().with_name("preview_dataset.json")
PREVIEW_LABEL = "PREVIEW · DATOS CONGELADOS · NO EN VIVO"


class PreviewDatasetError(RuntimeError):
    """The bundled demo dataset is missing or invalid; never fall back to prod."""


def is_vercel_preview() -> bool:
    """Use Vercel's platform environment, not a user-controlled enable flag."""
    return os.environ.get("VERCEL_ENV", "").casefold() == "preview"


def require_non_preview(resource: str) -> None:
    """Block access before credentials, clients, quota state, or I/O are touched."""
    if is_vercel_preview():
        raise RuntimeError("PREVIEW_ISOLATION: acceso a {} bloqueado".format(resource))


def _load_dataset() -> Dict[str, object]:
    try:
        dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PreviewDatasetError("El dataset congelado de Preview no está disponible") from error
    if not isinstance(dataset, dict) or not isinstance(dataset.get("metadata"), dict):
        raise PreviewDatasetError("El dataset congelado de Preview no tiene el formato esperado")
    if dataset["metadata"].get("nature") != "synthetic":
        raise PreviewDatasetError("El dataset de Preview no está marcado como sintético")
    return dataset


def preview_metadata() -> Dict[str, object]:
    metadata = copy.deepcopy(_load_dataset()["metadata"])
    metadata["label"] = PREVIEW_LABEL
    return metadata


def preview_payload(name: str, scenario: Optional[str] = None) -> Dict[str, object]:
    """Return a detached response object; callers cannot mutate the frozen source."""
    dataset = _load_dataset()
    if name not in {"partidos", "historico", "partidos_hoy", "admin_metricas"}:
        raise PreviewDatasetError("Vista de demostración desconocida")
    payload = copy.deepcopy(dataset[name])
    if not isinstance(payload, dict):
        raise PreviewDatasetError("Respuesta de demostración inválida")
    payload["preview"] = preview_metadata()

    # Keep the historic /partidos-hoy contract useful even if its redundant
    # materialized list is omitted from a later dataset revision.
    if name == "partidos_hoy" and not payload.get("partidos"):
        source = dataset.get("partidos", {})
        if isinstance(source, dict):
            payload["partidos"] = copy.deepcopy(source.get("partidos", []))

    if scenario == "empty":
        if name == "partidos":
            payload["partidos"] = []
            payload["picks_valor"] = []
            payload["total_picks_valor"] = 0
            payload["total_mercados_analizados"] = 0
            payload["total_mercados_sin_valor"] = 0
            payload["total_partidos_analizados"] = 0
        elif name == "partidos_hoy":
            payload["partidos"] = []
            payload["total_filtrado"] = 0
        elif name == "historico":
            payload["partidos"] = []
            payload["resumen"] = {
                "partidos": 0, "picks_verificados": 0, "ganados": 0,
                "perdidos": 0, "porcentaje_acierto": None, "picks_estimados": 0,
            }
        elif name == "admin_metricas":
            payload["mercados"] = []
            payload["datos_historicos"] = 0
            payload["ligas_configuradas"] = 0
            payload["evaluacion_automatica"] = None
    return payload


def preview_error_response(name: str) -> Dict[str, object]:
    return {
        "detail": "Error simulado de lectura en Preview; no se consultó ningún proveedor.",
        "code": "PREVIEW_SIMULATED_READ_ERROR",
        "resource": name,
        "preview": preview_metadata(),
    }


def scenario_error_payload() -> Dict[str, object]:
    return {
        "detail": "Error simulado de lectura en Preview; no se consultó ningún proveedor.",
        "preview": preview_metadata(),
    }


def decorate_preview_html(content: str) -> str:
    """Add a conspicuous demo badge and bootstrap only to Preview HTML responses."""
    metadata = preview_metadata()
    safe_info = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
    bootstrap = "<script>window.EDGE_PREVIEW_INFO = {}; </script>".format(safe_info)
    label = html.escape(str(metadata.get("label", PREVIEW_LABEL)))
    version = html.escape(str(metadata.get("version", "versión desconocida")))
    reference_date = html.escape(str(metadata.get("reference_date", "sin fecha")))
    banner = (
        '<aside class="preview-banner" role="status" style="position:sticky;top:0;z-index:9999;display:flex;flex-wrap:wrap;justify-content:center;gap:6px 14px;padding:9px 14px;color:#10233f;background:#dcecff;border-bottom:1px solid #91b8ec;font:700 13px/1.4 system-ui,sans-serif;text-align:center">'
        "<strong>{}</strong>"
        "<span>Dataset sintético {} · Fecha de referencia {}</span>"
        "</aside>"
    ).format(label, version, reference_date)
    if "<!-- EDGE_PREVIEW_BOOTSTRAP -->" in content:
        content = content.replace("<!-- EDGE_PREVIEW_BOOTSTRAP -->", bootstrap, 1)
    else:
        content = content.replace("</head>", bootstrap + "</head>", 1)
    if "<!-- EDGE_PREVIEW_BANNER -->" in content:
        content = content.replace("<!-- EDGE_PREVIEW_BANNER -->", banner, 1)
    else:
        content = content.replace("<body>", "<body>" + banner, 1)
    return content
