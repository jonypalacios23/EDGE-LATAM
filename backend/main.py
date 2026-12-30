from __future__ import annotations

import json
import hmac
import os
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple, Union
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, root_validator, validator

if __package__:
    from .operation_errors import OperationalError, SnapshotIntegrityConflict, correlation_id
    from .preview_mode import (
        is_vercel_preview, preview_error_response, preview_payload,
        decorate_preview_html,
    )
else:
    from operation_errors import OperationalError, SnapshotIntegrityConflict, correlation_id
    from preview_mode import (
        is_vercel_preview, preview_error_response, preview_payload,
        decorate_preview_html,
    )

if __package__:
    from .calibracion import metricas_calibracion
    from .calidad_ligas import liga_elegible, resumir_cobertura_ligas
    from .evaluacion import MODELO_VERSION, crear_snapshot, resumir_evidencia
    from .modelo_sombra_goles import calcular_sombra_goles
    from .api_football import (
        api_process,
        buscar_resultado_por_ids,
        obtener_cuotas_fixture,
        obtener_resultado_por_fixture_id,
        obtener_resultados_partidos,
    )
    from .cartelera import obtener_cartelera_diaria, partido_en_liga_habilitada
    from .historico_storage import (
        HistoryConflictError, HistoryReadError, HistoryStorageError,
        _blob_configured, _load_root_env, read_history, write_history,
    )
    from .corners import analizar_corners
    from .goles import analizar_goles
    from .kelly import calcular_kelly
    from .tarjetas import analizar_tarjetas
    from .tiros import analizar_tiros
    from .valor import liquidar_picks_finalizados, seleccionar_picks_dia
    from .validacion_entradas import (
        CUOTA_MINIMA, MAX_PROMEDIO_POR_MERCADO, normalizar_nombre_equipo,
        validar_equipos_distintos,
    )
else:
    from calibracion import metricas_calibracion
    from calidad_ligas import liga_elegible, resumir_cobertura_ligas
    from evaluacion import MODELO_VERSION, crear_snapshot, resumir_evidencia
    from modelo_sombra_goles import calcular_sombra_goles
    from api_football import (
        api_process,
        buscar_resultado_por_ids,
        obtener_cuotas_fixture,
        obtener_resultado_por_fixture_id,
        obtener_resultados_partidos,
    )
    from cartelera import obtener_cartelera_diaria, partido_en_liga_habilitada
    from historico_storage import (
        HistoryConflictError, HistoryReadError, HistoryStorageError,
        _blob_configured, _load_root_env, read_history, write_history,
    )
    from corners import analizar_corners
    from goles import analizar_goles
    from kelly import calcular_kelly
    from tarjetas import analizar_tarjetas
    from tiros import analizar_tiros
    from valor import liquidar_picks_finalizados, seleccionar_picks_dia
    from validacion_entradas import (
        CUOTA_MINIMA, MAX_PROMEDIO_POR_MERCADO, normalizar_nombre_equipo,
        validar_equipos_distintos,
    )

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def contexto_de_consumo_api(request, call_next):
    ruta = request.url.path
    procesos = {
        "/api/cron/capturar-prepartido": "captura_prepartido",
        "/api/cron/actualizar-partidos": "actualizacion_resultados",
        "/api/cron/evaluar-modelo": "evaluacion",
    }
    proceso = procesos.get(ruta, "lista_publica" if ruta in {"/api/partidos", "/partidos-hoy"} else "api_otro")
    with api_process(proceso):
        try:
            return await call_next(request)
        except HistoryStorageError as error:
            request_id = correlation_id()
            print(json.dumps({
                "event": "request_storage_failure",
                "route": ruta,
                "dependency": error.dependency,
                "code": error.code,
                "stage": "storage",
                "correlation_id": request_id,
            }, sort_keys=True))
            return JSONResponse(status_code=503, content={"detail": {
                "code": error.code,
                "correlation_id": request_id,
            }})
        except OperationalError as error:
            request_id = correlation_id()
            print(json.dumps({
                "event": "request_dependency_failure",
                "route": ruta,
                "dependency": error.dependency,
                "code": error.code,
                "provider_status": error.provider_status,
                "correlation_id": request_id,
            }, sort_keys=True))
            status = error.status_code if error.status_code >= 400 else 503
            return JSONResponse(status_code=status, content={"detail": error.as_dict(request_id)})
        except Exception as error:
            if ruta not in {"/api/partidos", "/api/historico"}:
                raise
            request_id = correlation_id()
            print(json.dumps({
                "event": "request_internal_failure",
                "route": ruta,
                "dependency": "application",
                "code": "PUBLIC_READ_OR_UPDATE_FAILED",
                "stage": "route_handler",
                "error_type": type(error).__name__,
                "correlation_id": request_id,
            }, sort_keys=True))
            code = "PARTIDOS_UPDATE_FAILED" if ruta == "/api/partidos" else "HISTORY_READ_FAILED"
            return JSONResponse(status_code=503, content={"detail": {
                "code": code,
                "correlation_id": request_id,
            }})


def _contenido_admin() -> str:
    ruta = Path(__file__).resolve().parent.parent / "frontend" / "admin.html"
    try:
        return ruta.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return "<!doctype html><html lang='es'><meta charset='utf-8'><h1>Panel interno no disponible</h1></html>"


@app.get("/admin", include_in_schema=False, response_class=HTMLResponse)
@app.get("/admin.html", include_in_schema=False, response_class=HTMLResponse)
@app.get("/api/control-interno", include_in_schema=False, response_class=HTMLResponse)
def pagina_admin() -> HTMLResponse:
    contenido = _contenido_admin()
    if is_vercel_preview():
        try:
            contenido = decorate_preview_html(contenido)
        except Exception:
            return HTMLResponse("<!doctype html><h1>Preview dataset no disponible</h1>", status_code=503)
    return HTMLResponse(contenido, headers={"Cache-Control": "no-store"})


@app.get("/api/admin/metricas")
def obtener_metricas_admin(
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    preview_case: Optional[str] = None,
) -> Dict[str, object]:
    if is_vercel_preview():
        if preview_case == "error":
            raise HTTPException(status_code=503, detail=preview_error_response("admin_metricas"))
        try:
            return preview_payload("admin_metricas", preview_case)
        except Exception:
            raise HTTPException(status_code=503, detail="Dataset congelado de Preview no disponible")
    _load_root_env()
    token_configurado = os.environ.get("EDGE_ADMIN_TOKEN")
    if not token_configurado:
        raise HTTPException(status_code=503, detail="Configura EDGE_ADMIN_TOKEN para habilitar el panel interno.")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, token_configurado):
        raise HTTPException(status_code=403, detail="Token de administrador inválido.")
    try:
        payload, _ = read_history(_ruta_historico())
        partidos = payload.get("partidos", []) if isinstance(payload, dict) else []
    except Exception as error:
        print(json.dumps({
            "event": "admin_history_read_failed",
            "dependency": "vercel_blob",
            "code": error.code if isinstance(error, HistoryStorageError) else type(error).__name__,
            "stage": "admin_history_read",
            "correlation_id": correlation_id(),
        }, sort_keys=True))
        raise HTTPException(status_code=503, detail="El histórico no está disponible temporalmente.")
    partidos = [partido for partido in partidos if isinstance(partido, dict) and partido_en_liga_habilitada(partido)]
    resumen = resumir_evidencia(partidos)
    resumen["mercados"] = _completar_ligas_panel(resumen.get("mercados", []))
    resumen["persistencia"] = "vercel_blob" if _blob_configured() else "archivo_local"
    resumen["datos_historicos"] = len(partidos)
    resumen["ligas_configuradas"] = _cantidad_ligas_configuradas()
    ultimo_calculo = payload.get("evaluacion_automatica") if isinstance(payload, dict) else None
    resumen["evaluacion_automatica"] = ultimo_calculo if isinstance(ultimo_calculo, dict) else None
    return resumen


_ETIQUETAS_MERCADO_ADMIN = {
    "corners_over_8_5": "Córners · Más de 8.5",
    "goles_over_2_5": "Goles · Más de 2.5",
    "tarjetas_over_4_5": "Tarjetas · Más de 4.5",
    "tiros_over_8_5": "Tiros a puerta · Más de 8.5",
    "doble_oportunidad_1x": "Doble oportunidad · 1X",
}


def _clave_admin(valor: object) -> str:
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    texto = "".join(caracter for caracter in texto if not unicodedata.combining(caracter))
    return " ".join(texto.replace("-", " ").split())


def _configuracion_ligas_admin() -> list:
    ruta = Path(__file__).resolve().parent / "ligas_habilitadas.json"
    try:
        contenido = json.loads(ruta.read_text(encoding="utf-8"))
        return [fila for fila in contenido.get("ligas_habilitadas", []) if isinstance(fila, dict)]
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []


def _cantidad_ligas_configuradas() -> int:
    return len(_configuracion_ligas_admin())


def _completar_ligas_panel(mercados: object) -> list:
    """Keep every configured competition visible, including those still collecting data."""
    filas = mercados if isinstance(mercados, list) else []
    resultado = []
    tipos = tuple(_ETIQUETAS_MERCADO_ADMIN)
    for liga in _configuracion_ligas_admin():
        pais = _clave_admin(liga.get("pais"))
        nombres = {
            _clave_admin(liga.get("liga_api")),
            _clave_admin(liga.get("liga_app")),
        }
        nombres.discard("")
        visible = liga.get("nombre_visible") or liga.get("liga_app") or liga.get("liga_api") or "Liga"
        for tipo in tipos:
            coincidentes = [
                fila for fila in filas
                if isinstance(fila, dict)
                and fila.get("mercado") == tipo
                and _clave_admin(fila.get("pais")) == pais
                and _clave_admin(fila.get("liga")) in nombres
            ]
            if coincidentes:
                for fila in coincidentes:
                    salida = dict(fila)
                    salida["liga"] = visible
                    salida["pais"] = liga.get("pais", "")
                    salida["mercado"] = _ETIQUETAS_MERCADO_ADMIN[tipo]
                    resultado.append(salida)
            else:
                resultado.append({
                    "liga": visible,
                    "pais": liga.get("pais", ""),
                    "mercado": _ETIQUETAS_MERCADO_ADMIN[tipo],
                    "version_modelo": "—",
                    "partidos_finalizados_oficiales": 0,
                    "resultados_estimados_ignorados": 0,
                    "n_picks_con_cuotas_reales": 0,
                    "estado_evidencia": "RECOPILANDO",
                    "motivo_estado": "La liga está habilitada; aparecerán métricas cuando se registren pronósticos y resultados oficiales.",
                    "es_suficiente_para_declarar_edge": False,
                    "datos_disponibles": False,
                })
    return sorted(resultado, key=lambda fila: (_clave_admin(fila.get("liga")), str(fila.get("mercado", ""))))


def _ruta_historico() -> Path:
    configurada = os.environ.get("EDGE_HISTORY_FILE")
    return Path(configurada).expanduser() if configurada else Path(__file__).resolve().parent / "historico_partidos.json"


def _cron_http_error(error: Exception, request_id: str, default_code: str) -> HTTPException:
    if isinstance(error, OperationalError):
        detail = error.as_dict(request_id)
        status_code = error.status_code
    elif isinstance(error, HistoryStorageError):
        detail = {
            "code": error.code,
            "dependency": getattr(
                error,
                "dependency",
                "vercel_blob" if _blob_configured() else "history_file",
            ),
            "retryable": isinstance(error, HistoryConflictError),
            "correlation_id": request_id,
        }
        status_code = 503
    else:
        detail = {
            "code": default_code,
            "dependency": "internal",
            "retryable": False,
            "error_type": type(error).__name__,
            "correlation_id": request_id,
        }
        status_code = 503
    print(json.dumps({"event": "cron_failure", **detail}, ensure_ascii=False, sort_keys=True))
    return HTTPException(
        status_code=status_code,
        detail=detail,
        headers={"X-Correlation-ID": request_id},
    )


def _error_code(error: Exception) -> str:
    if isinstance(error, OperationalError):
        return error.code
    if isinstance(error, HistoryStorageError):
        return error.code
    return "INTERNAL_{}".format(type(error).__name__.upper())


def _validar_cron(authorization: Optional[str]) -> str:
    request_id = correlation_id()
    _load_root_env()
    secreto = os.environ.get("CRON_SECRET")
    if not secreto:
        error = OperationalError(
            "configuration", "CONFIG_CRON_SECRET_MISSING",
            "Falta configuración de cron", retryable=False,
        )
        raise _cron_http_error(error, request_id, "CONFIG_CRON_SECRET_MISSING")
    esperado = "Bearer {}".format(secreto)
    if not authorization or not hmac.compare_digest(authorization, esperado):
        error = OperationalError(
            "authentication", "CRON_AUTH_INVALID",
            "Autenticación de cron inválida", status_code=403, retryable=False,
        )
        raise _cron_http_error(error, request_id, "CRON_AUTH_INVALID")
    return request_id


def _fecha_local_partido(partido: Dict[str, object]) -> str:
    fecha_texto = str(partido.get("fecha", ""))
    try:
        fecha = datetime.fromisoformat(fecha_texto.replace("Z", "+00:00"))
        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=ZoneInfo("UTC"))
        return fecha.astimezone(ZoneInfo("America/Bogota")).date().isoformat()
    except ValueError:
        return fecha_texto.split("T", 1)[0]


def _clave_partido(partido: Dict[str, object]) -> str:
    fixture_id = partido.get("fixture_id")
    if fixture_id is not None:
        return "fixture:{}".format(fixture_id)
    return "{}:{}:{}:{}".format(
        _fecha_local_partido(partido), partido.get("local_id", ""), partido.get("visitante_id", ""),
        partido.get("local", ""),
    )


_SNAPSHOT_IMMUTABLE_FIELDS = (
    "snapshot_id", "prediccion_id", "fixture_id", "modelo_version", "integridad_version",
    "pre_partido", "tipo_captura", "mercados", "modelos_sombra",
)


def _contenido_snapshot_inmutable(snapshot: Dict[str, object]) -> str:
    """Canonical evidence only; capture time and elapsed minutes are operational metadata."""
    contenido = {campo: snapshot.get(campo) for campo in _SNAPSHOT_IMMUTABLE_FIELDS}
    return json.dumps(contenido, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _cuotas_cache_vigente(cuotas: object) -> bool:
    if not isinstance(cuotas, dict) or not isinstance(cuotas.get("_meta"), dict):
        return False
    meta = cuotas["_meta"]
    try:
        capturada = datetime.fromisoformat(str(meta.get("capturada_en", "")).replace("Z", "+00:00"))
        if capturada.tzinfo is None:
            capturada = capturada.replace(tzinfo=timezone.utc)
        edad = (datetime.now(timezone.utc) - capturada.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return False
    limite = 3 * 60 * 60 if meta.get("api_ok") is True else 60
    return 0 <= edad < limite


def _estado_terminal_oficial(resultado: object) -> bool:
    if not isinstance(resultado, dict):
        return False
    return str(resultado.get("estado_corto", "")).upper() in {"FT", "AET", "PEN", "CANC", "PST", "ABD", "AWD", "WO"}


def _combinar_historico(contenido: Dict[str, object], partidos: list) -> Tuple[Dict[str, object], bool]:
    """Merge updates in place without dropping any pre-existing history row."""
    archivados = contenido.get("partidos", [])
    if not isinstance(archivados, list):
        raise HistoryReadError("El campo partidos del histórico no es una lista")
    por_clave = {}
    for existente in archivados:
        if isinstance(existente, dict):
            por_clave.setdefault(_clave_partido(existente), existente)
    combinado = list(archivados)
    cambio = False
    for partido in partidos:
        if not isinstance(partido, dict) or not isinstance(partido.get("picks_valor"), list):
            continue
        clave = _clave_partido(partido)
        anterior = por_clave.get(clave)
        anterior_json = json.dumps(anterior, ensure_ascii=False, sort_keys=True) if anterior else None
        predicciones = list(anterior.get("predicciones", [])) if anterior and isinstance(anterior.get("predicciones"), list) else []
        tipos_captura = {
            str(item.get("tipo_captura"))
            for item in predicciones if isinstance(item, dict) and item.get("pre_partido") is True
        }
        # Legacy pre-match snapshots count as the first suggestion.
        if any(
            isinstance(item, dict) and item.get("pre_partido") is True and not item.get("tipo_captura")
            for item in predicciones
        ):
            tipos_captura.add("primera_sugerencia")
        capturas = []
        if partido.get("es_finalizado") or partido.get("captura_habilitada") is False:
            capturas = []
        elif partido.get("captura_cierre_prepartido"):
            if "primera_sugerencia" not in tipos_captura:
                capturas.append("primera_sugerencia")
            if "cierre_prepartido_15m" not in tipos_captura:
                capturas.append("cierre_prepartido_15m")
        elif "primera_sugerencia" not in tipos_captura:
            capturas.append("primera_sugerencia")
        actual = {
            "fixture_id": partido.get("fixture_id"),
            "local_id": partido.get("local_id"),
            "visitante_id": partido.get("visitante_id"),
            "fecha": partido.get("fecha"),
            "fecha_local": _fecha_local_partido(partido),
            "league_id": partido.get("league_id"),
            "modelo_version": partido.get("modelo_version") or MODELO_VERSION,
            "liga": partido.get("liga") or partido.get("liga_api") or "",
            "pais": partido.get("pais", ""),
            "local": partido.get("local", ""),
            "visitante": partido.get("visitante", ""),
            "estado": partido.get("estado", "FINALIZADO"),
            "es_finalizado": bool(partido.get("es_finalizado")),
            "marcador_final": partido.get("marcador_final"),
            "resultado_fuente": (partido.get("resultado_real") or {}).get("fuente") if isinstance(partido.get("resultado_real"), dict) else partido.get("resultado_fuente"),
            "resultado_real": partido.get("resultado_real"),
            "odds": partido.get("odds", {}),
            "picks_valor": partido.get("picks_valor", []),
        }
        for campo in ("clasificacion_observacion", "origen_registro", "captura_prepartido_verificable"):
            if partido.get(campo) is not None:
                actual[campo] = partido[campo]
        # Recreate the current canonical candidate for existing capture types
        # too. A matching ID with altered immutable fields must not be silently
        # skipped just because the capture type was already present.
        tipos_a_verificar = sorted(tipos_captura | set(capturas))
        for tipo_captura in tipos_a_verificar:
            snapshot = crear_snapshot(partido, tipo_captura=tipo_captura)
            if snapshot and snapshot.get("pre_partido"):
                existentes = [
                    item for item in predicciones
                    if isinstance(item, dict)
                    and item.get("snapshot_id") == snapshot.get("snapshot_id")
                ]
                if existentes:
                    nuevo_contenido = _contenido_snapshot_inmutable(snapshot)
                    if any(
                        _contenido_snapshot_inmutable(item) != nuevo_contenido
                        for item in existentes
                    ):
                        raise SnapshotIntegrityConflict(str(snapshot.get("snapshot_id")))
                    # Same ID + same immutable evidence is idempotent. Metadata
                    # such as captured_at/minutes_before_start may differ safely.
                elif tipo_captura in capturas:
                    predicciones.append(snapshot)
        # Snapshots are an immutable evidence trail. Do not trim or rewrite them.
        actual["predicciones"] = predicciones
        if anterior:
            picks_anteriores = {
                p.get("tipo"): dict(p)
                for p in anterior.get("picks_valor", [])
                if isinstance(p, dict)
            }
            campos_liquidacion = (
                "resultado_pick", "total_real", "total_estimado", "resultado_fuente",
                "resultado_nota", "resultado_estimado", "marcador_final", "resultado_disponible_en",
            )
            if partido.get("es_finalizado"):
                for pick_nuevo in actual["picks_valor"]:
                    tipo = pick_nuevo.get("tipo")
                    pick_previo = picks_anteriores.get(tipo)
                    if pick_previo is None:
                        picks_anteriores[tipo] = pick_nuevo
                        continue
                    previo_oficial = pick_previo.get("resultado_pick") and not pick_previo.get("resultado_estimado")
                    nuevo_oficial = pick_nuevo.get("resultado_pick") and not pick_nuevo.get("resultado_estimado")
                    if nuevo_oficial or not previo_oficial:
                        for campo in campos_liquidacion:
                            if campo in pick_nuevo:
                                pick_previo[campo] = pick_nuevo[campo]
            actual["picks_valor"] = list(picks_anteriores.values()) or actual["picks_valor"]
            # Refresh only live score/status; preserve pre-match names and picks.
            for campo in ("marcador_final", "estado", "fecha_local", "es_finalizado", "local_id", "visitante_id", "league_id", "resultado_fuente"):
                if actual.get(campo):
                    anterior[campo] = actual[campo]
            if isinstance(actual.get("resultado_real"), dict):
                resultado_previo = anterior.get("resultado_real")
                resultado_actual = dict(resultado_previo) if isinstance(resultado_previo, dict) else {}
                # Poll time is operational metadata, not a new result. Updating
                # it on every public refresh causes needless CAS writes and
                # amplifies ETag contention for otherwise unchanged finals.
                resultado_actual.update({
                    campo: valor for campo, valor in actual["resultado_real"].items()
                    if valor is not None and campo != "consultado_en"
                })
                if "consultado_en" not in resultado_actual and actual["resultado_real"].get("consultado_en"):
                    resultado_actual["consultado_en"] = actual["resultado_real"]["consultado_en"]
                anterior["resultado_real"] = resultado_actual
            if isinstance(actual.get("odds"), dict) and actual["odds"]:
                anterior["odds"] = actual["odds"]
            anterior["picks_valor"] = actual["picks_valor"]
            anterior["predicciones"] = actual["predicciones"]
            if json.dumps(anterior, ensure_ascii=False, sort_keys=True) != anterior_json:
                anterior["actualizado_en"] = datetime.now(ZoneInfo("UTC")).isoformat()
                cambio = True
            # Existing records remain in their original list position. We only
            # enrich the matching fixture; unrelated/duplicate legacy rows stay.
        else:
            actual["actualizado_en"] = datetime.now(ZoneInfo("UTC")).isoformat()
            combinado.append(actual)
            por_clave[clave] = actual
            cambio = True
    if cambio:
        salida = dict(contenido)
        salida["partidos"] = combinado
        return salida, True
    return contenido, False


def _guardar_historico(partidos: list, max_intentos: int = 4) -> None:
    """Merge and persist with bounded ETag retries; fail closed on every storage error."""
    ruta = _ruta_historico()
    storage_request_id = correlation_id()
    for intento in range(1, max_intentos + 1):
        # A read error intentionally propagates. Never replace it with an empty
        # payload, which could erase Blob data on the subsequent write.
        contenido, etag = read_history(ruta, request_id=storage_request_id)
        combinado, cambio = _combinar_historico(contenido, partidos)
        if not cambio:
            return
        try:
            write_history(combinado, ruta, expected_etag=etag, request_id=storage_request_id)
            return
        except HistoryConflictError:
            if intento == max_intentos:
                raise
            # Re-read and merge again on the next iteration. No blind overwrite.
            continue
    raise HistoryConflictError("Se agotaron los reintentos de concurrencia del histórico")


def _intentar_guardar_historico(partidos: list, etapa: str) -> bool:
    """Return persistence status so a storage conflict does not blank the board."""
    try:
        _guardar_historico(partidos)
        return True
    except HistoryStorageError as error:
        print(json.dumps({
            "event": "history_persist_failed",
            "dependency": getattr(error, "dependency", "vercel_blob"),
            "code": error.code,
            "stage": etapa,
            "correlation_id": correlation_id(),
        }, ensure_ascii=False, sort_keys=True))
        return False


def liquidar_mercado(
    resultado: Optional[Dict[str, object]],
    mercado: Dict[str, object],
) -> Dict[str, object]:
    """Liquida un mercado solo con estadísticas de API-Football."""
    tipo = str(mercado.get("tipo", "")).strip().casefold()
    direccion = str(mercado.get("direccion", "mas")).strip().casefold()
    linea = mercado.get("linea")
    nombre = {
        "corners": "Córners",
        "corner": "Córners",
        "tarjetas": "Tarjetas",
        "cards": "Tarjetas",
        "goles": "Goles",
        "goals": "Goles",
        "tiros": "Tiros a puerta",
        "tiros_a_puerta": "Tiros a puerta",
        "shots_on_target": "Tiros a puerta",
    }.get(tipo, tipo.title() or "Mercado")

    def salida(estado: str, total: Optional[int] = None, detalle: Optional[str] = None) -> Dict[str, object]:
        if estado == "ANULADO / REEMBOLSO":
            if resultado and str(resultado.get("estado", "")).casefold() in {"suspendido", "cancelado"}:
                texto = "Partido suspendido o cancelado - ANULADO / REEMBOLSO"
            else:
                texto = "Finalizado - {} reales: {} - Línea: {} = ANULADO / REEMBOLSO".format(nombre, total, linea)
        elif estado == "PENDIENTE" and resultado and resultado.get("estado") == "finalizado":
            texto = "Esperando estadística oficial API-Football"
        elif estado == "PENDIENTE":
            texto = "PENDIENTE"
        elif estado == "GANADO" or estado == "PERDIDO":
            texto = detalle or "Finalizado - {} reales: {} - Línea: {} {} = {}".format(
                nombre,
                total,
                "Más de" if direccion in {"mas", "más", "over"} else "Menos de" if direccion in {"menos", "under"} else "",
                linea,
                estado,
            )
        else:
            texto = detalle or estado
        return {
            "estado": estado,
            "texto": texto,
            "total_real": total,
            "linea": linea,
            "tipo": tipo,
            "fuente": "API-Football",
        }

    if resultado is None:
        return salida("PENDIENTE")
    estado_partido = str(resultado.get("estado", "")).casefold()
    if estado_partido in {"suspendido", "cancelado"}:
        return salida("ANULADO / REEMBOLSO")
    if estado_partido != "finalizado":
        return salida("PENDIENTE")

    resultado_por_tipo = {
        "corners": "corners_total",
        "corner": "corners_total",
        "tarjetas": "tarjetas_total",
        "cards": "tarjetas_total",
        "tiros": "tiros_a_puerta_total",
        "tiros_a_puerta": "tiros_a_puerta_total",
        "shots_on_target": "tiros_a_puerta_total",
    }
    clave = resultado_por_tipo.get(tipo)
    total = resultado.get(clave) if clave else None
    if total is None or linea is None:
        return salida("PENDIENTE")
    try:
        total_real = float(total)
        linea_real = float(linea)
    except (TypeError, ValueError):
        return salida("PENDIENTE")

    if direccion in {"mas", "over", "más"}:
        estado_apuesta = "GANADO" if total_real > linea_real else "PERDIDO" if total_real < linea_real else "ANULADO / REEMBOLSO"
    elif direccion in {"menos", "under"}:
        estado_apuesta = "GANADO" if total_real < linea_real else "PERDIDO" if total_real > linea_real else "ANULADO / REEMBOLSO"
    else:
        return salida("PENDIENTE", detalle="Tipo de línea no reconocido")
    label = {"corners": "córners", "corner": "córners", "tarjetas": "tarjetas", "cards": "tarjetas", "tiros": "tiros a puerta", "tiros_a_puerta": "tiros a puerta", "shots_on_target": "tiros a puerta"}.get(tipo, nombre.casefold())
    if estado_apuesta == "ANULADO / REEMBOLSO":
        return salida(estado_apuesta, int(total_real))
    return salida(
        estado_apuesta,
        int(total_real),
        detalle="Fuente: API-Football - {} {} - Línea {} = {}".format(
            int(total_real), label, linea, estado_apuesta
        ),
    )


@app.get("/partidos-hoy")
def obtener_partidos_hoy(
    local: Optional[str] = None,
    visitante: Optional[str] = None,
    preview_case: Optional[str] = None,
) -> Dict[str, object]:
    if is_vercel_preview():
        if preview_case == "error":
            raise HTTPException(status_code=503, detail=preview_error_response("partidos_hoy"))
        try:
            datos = preview_payload("partidos_hoy", preview_case)
        except Exception:
            raise HTTPException(status_code=503, detail="Dataset congelado de Preview no disponible")
        if local and visitante:
            datos["partidos"] = [
                partido for partido in datos.get("partidos", [])
                if str(partido.get("local", "")).casefold() == local.casefold()
                and str(partido.get("visitante", "")).casefold() == visitante.casefold()
            ]
            datos["total_filtrado"] = len(datos["partidos"])
        return datos
    ruta_partidos = Path(__file__).resolve().parent / "partidos_hoy.json"
    try:
        with ruta_partidos.open("r", encoding="utf-8") as archivo:
            datos = json.load(archivo)
        if isinstance(datos, dict) and isinstance(datos.get("partidos"), list):
            datos["partidos"] = [
                partido for partido in datos["partidos"]
                if isinstance(partido, dict) and partido_en_liga_habilitada(partido)
            ]
            if local and visitante:
                datos["partidos"] = [
                    partido for partido in datos["partidos"]
                    if str(partido.get("local", "")).casefold() == local.casefold()
                    and str(partido.get("visitante", "")).casefold() == visitante.casefold()
                ]
            error_api = False
            try:
                partidos_api = [
                    partido for partido in datos["partidos"]
                    if isinstance(partido, dict) and partido_en_liga_habilitada(partido)
                ]
                resultados_api = obtener_resultados_partidos(partidos_api)
                error_api = False
            except Exception as error:
                if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                    raise
                print(json.dumps({
                    "event": "api_results_lookup_failed",
                    "dependency": "api_football",
                    "code": error.code if isinstance(error, OperationalError) else type(error).__name__,
                    "stage": "team_date_results",
                    "correlation_id": correlation_id(),
                }, sort_keys=True))
                resultados_api = []
                error_api = True
            for partido in datos["partidos"]:
                if isinstance(partido, dict):
                    resultado_real = buscar_resultado_por_ids(
                        partido.get("local_id"),
                        partido.get("visitante_id"),
                        resultados_api,
                    )
                    if resultados_api and resultado_real is None:
                        print(
                            "API-Football: sin coincidencia para {} vs {}".format(
                                partido.get("local", ""),
                                partido.get("visitante", ""),
                            )
                        )
                    partido["resultado_real"] = resultado_real
                    partido["datos_en_vivo"] = resultado_real is not None
                    liquidaciones = {}
                    mercados = partido.get("mercados", {})
                    if isinstance(mercados, dict):
                        for clave_mercado, datos_mercado in mercados.items():
                            if isinstance(datos_mercado, dict):
                                liquidacion = liquidar_mercado(resultado_real, datos_mercado)
                                liquidaciones[clave_mercado] = liquidacion
                    partido["liquidaciones"] = liquidaciones
            datos["error_api"] = error_api
            datos["tiene_datos_en_vivo"] = any(
                isinstance(partido, dict) and partido.get("datos_en_vivo")
                for partido in datos["partidos"]
            )
            return datos
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    return {"partidos": []}


@app.get("/api/partidos")
def obtener_partidos_api(registrar_capturas: bool = True, preview_case: Optional[str] = None) -> Dict[str, object]:
    """Serve today's match file enriched with value picks and final results."""
    if is_vercel_preview():
        if preview_case == "error":
            raise HTTPException(status_code=503, detail=preview_error_response("partidos"))
        try:
            return preview_payload("partidos", preview_case)
        except Exception:
            raise HTTPException(status_code=503, detail="Dataset congelado de Preview no disponible")
    ruta_partidos = Path(__file__).resolve().parent / "partidos_hoy.json"
    try:
        with ruta_partidos.open("r", encoding="utf-8") as archivo:
            datos = json.load(archivo)
        if not isinstance(datos, dict) or not isinstance(datos.get("partidos"), list):
            return {"partidos": [], "picks_valor": []}
        datos["error_api"] = False
        persistencia_resultados_oficiales: Optional[bool] = None

        # Validate persistent history before spending provider quota or doing
        # any update work. A failed read must not masquerade as empty history.
        historial_calibracion, _ = read_history(_ruta_historico())
        if not isinstance(historial_calibracion, dict) or not isinstance(historial_calibracion.get("partidos"), list):
            raise HistoryReadError("El histórico no tiene el formato esperado")

        hoy = datetime.now(ZoneInfo("America/Bogota")).date()
        partidos = []
        cartelera_actualizada = False
        try:
            partidos = obtener_cartelera_diaria(hoy)
            cartelera_actualizada = bool(partidos)
        except Exception as error:
            if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                raise
            datos["error_api"] = True
            datos["error_code"] = _error_code(error)
            print(json.dumps({"event": "cartelera_failure", "code": datos["error_code"]}, sort_keys=True))
        if not cartelera_actualizada:
            partidos = [
                partido for partido in datos["partidos"]
                if isinstance(partido, dict) and partido_en_liga_habilitada(partido)
            ]
            try:
                resultados_api = obtener_resultados_partidos(partidos)
                datos["error_api"] = False
            except Exception as error:
                if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                    raise
                datos["error_api"] = True
                datos["error_code"] = _error_code(error)
                print(json.dumps({"event": "manual_results_failure", "code": datos["error_code"]}, sort_keys=True))
                resultados_api = []
        else:
            resultados_api = []
            datos["total_partidos_api"] = len(partidos)
            # Keep the manually selected prior-day fixtures in the settlement flow
            # so they can be archived even after the live board advances to today.
            previos_manuales = [
                partido for partido in datos["partidos"]
                if isinstance(partido, dict)
                and partido_en_liga_habilitada(partido)
                and _fecha_local_partido(partido) < hoy.isoformat()
                and _clave_partido(partido) not in {_clave_partido(p) for p in partidos}
            ]
            if previos_manuales:
                try:
                    resultados_api = obtener_resultados_partidos(previos_manuales)
                except Exception as error:
                    if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                        raise
                    datos["error_api"] = True
                    datos["error_code"] = _error_code(error)
                    print(json.dumps({"event": "prior_results_failure", "code": datos["error_code"]}, sort_keys=True))
                    resultados_api = []
                # Do not carry stale manual rows into today's active workflow.
                # Re-add only fixtures for which the provider confirms a
                # terminal status; unresolved past games remain non-evaluable.
                previos_manuales = [
                    partido for partido in previos_manuales
                    if _estado_terminal_oficial(buscar_resultado_por_ids(
                        partido.get("local_id"), partido.get("visitante_id"), resultados_api,
                    ))
                ]
                partidos.extend(previos_manuales)

        for partido in partidos:
            if cartelera_actualizada and "resultado_real" in partido:
                resultado = partido.get("resultado_real")
            else:
                resultado = buscar_resultado_por_ids(
                    partido.get("local_id"), partido.get("visitante_id"), resultados_api,
                )
            # The date scoreboard can lag behind a fixture in another
            # competition. Revalidate by ID when it is live, or when today's
            # kickoff has passed but the date feed still says it is pending.
            resultado_corto = str((resultado or {}).get("estado_corto", "")).upper()
            try:
                fecha_inicio = datetime.fromisoformat(
                    str(partido.get("fecha", "")).replace("Z", "+00:00")
                )
                if fecha_inicio.tzinfo is None:
                    fecha_inicio = fecha_inicio.replace(tzinfo=ZoneInfo("UTC"))
                minutos_desde_inicio = (
                    datetime.now(ZoneInfo("UTC")) - fecha_inicio
                ).total_seconds() / 60.0
                inicio_ya_paso = (
                    fecha_inicio <= datetime.now(ZoneInfo("UTC"))
                    and _fecha_local_partido(partido) == hoy.isoformat()
                )
            except ValueError:
                inicio_ya_paso = False
                minutos_desde_inicio = None
            estados_terminales = {"FT", "AET", "PEN", "CANC", "PST", "ABD", "AWD", "WO"}
            debe_revalidar = (
                resultado_corto in {"1H", "HT", "2H", "ET", "BT", "P", "LIVE"}
                or (inicio_ya_paso and resultado_corto not in estados_terminales)
            )
            if debe_revalidar:
                try:
                    resultado_actualizado = obtener_resultado_por_fixture_id(partido.get("fixture_id"))
                    if resultado_actualizado is not None:
                        resultado = resultado_actualizado
                        print(
                            "API-Football fixture refresh id={} status={} elapsed={}".format(
                                partido.get("fixture_id"),
                                resultado.get("estado_corto"),
                                resultado.get("minuto"),
                            )
                        )
                    else:
                        print(
                            "API-Football fixture refresh id={} sin respuesta; se conserva el estado anterior".format(
                                partido.get("fixture_id")
                            )
                        )
                except Exception as error:
                    if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                        raise
                    print(
                        "Error revalidando fixture {} por ID: {}".format(
                            partido.get("fixture_id"), error
                        )
                    )
            # Some competitions can return a frozen live minute by fixture ID.
            # If the reported live state is over 150 minutes past kickoff,
            # cross-check the same fixture through both team/date endpoints;
            # these requests include the required season parameter.
            if (
                str((resultado or {}).get("estado_corto", "")).upper()
                in {"1H", "HT", "2H", "ET", "BT", "P", "LIVE"}
                and minutos_desde_inicio is not None
                and minutos_desde_inicio >= 150
            ):
                try:
                    resultados_por_equipo = obtener_resultados_partidos([partido])
                    resultado_por_equipo = buscar_resultado_por_ids(
                        partido.get("local_id"), partido.get("visitante_id"), resultados_por_equipo,
                    )
                    estado_equipo = str(
                        (resultado_por_equipo or {}).get("estado_corto", "")
                    ).upper()
                    if estado_equipo in estados_terminales:
                        resultado = resultado_por_equipo
                    print(
                        "API-Football team/date cross-check fixture={} status={}".format(
                            partido.get("fixture_id"), estado_equipo or "sin coincidencia"
                        )
                    )
                except Exception as error:
                    if isinstance(error, OperationalError) and error.code.startswith("API_QUOTA_"):
                        raise
                    print(
                        "Error API-Football team/date cross-check fixture={}: {}".format(
                            partido.get("fixture_id"), error
                        )
                    )
                estado_final_cruzado = str(
                    (resultado or {}).get("estado_corto", "")
                ).upper() in {"FT", "AET", "PEN"}
                if not estado_final_cruzado:
                    # Never present a frozen live clock as current. Keep the
                    # market unsettled until API-Football supplies a terminal
                    # status and official statistics.
                    resultado = dict(resultado or {})
                    resultado["estado_original_api"] = resultado.get("estado_corto")
                    resultado["estado"] = "pendiente"
                    resultado["estado_corto"] = "TBD"
                    resultado["estado_texto"] = "Esperando confirmación de API-Football"
                    resultado["minuto"] = None
                    resultado["marcador_local"] = None
                    resultado["marcador_visitante"] = None
                    resultado["estado_atrasado"] = True
                    print(
                        "API-Football estado atrasado fixture={}; no se muestra como EN VIVO".format(
                            partido.get("fixture_id")
                        )
                    )
            partido["resultado_real"] = resultado
            if resultado is not None:
                partido["datos_en_vivo"] = True
                partido["estado_api"] = resultado.get("estado_corto")
                if resultado.get("marcador_local") is not None:
                    partido["goles_local"] = resultado["marcador_local"]
                if resultado.get("marcador_visitante") is not None:
                    partido["goles_visitante"] = resultado["marcador_visitante"]

            fecha_partido = _fecha_local_partido(partido)
            estado_api = str((resultado or {}).get("estado", "")).casefold()
            estado_api_corto = str((resultado or {}).get("estado_corto", "")).upper()
            estado_guardado = str(partido.get("estado", "")).upper()
            finalizado = (
                estado_api == "finalizado"
                or estado_api_corto in {"FT", "AET", "PEN"}
                or (resultado is None and estado_guardado in {"FT", "AET", "PEN", "FINISHED", "FINALIZADO"})
            )
            partido["es_finalizado"] = finalizado
            if finalizado:
                partido["estado"] = "FINALIZADO"
                goles_local = partido.get("goles_local")
                goles_visitante = partido.get("goles_visitante")
                if goles_local is not None and goles_visitante is not None:
                    partido["marcador_final"] = "{}-{}".format(goles_local, goles_visitante)
            elif resultado is not None:
                partido["estado"] = resultado.get("estado_texto") or resultado.get("estado", "PENDIENTE")

        historial_calibracion["partidos"] = [
            partido for partido in historial_calibracion.get("partidos", [])
            if isinstance(partido, dict) and partido_en_liga_habilitada(partido)
        ]
        historico_por_fixture = {
            str(anterior.get("fixture_id")): anterior
            for anterior in historial_calibracion.get("partidos", [])
            if isinstance(anterior, dict) and anterior.get("fixture_id") is not None
        }

        # Final results can be archived even if later odds/pick work fails. A
        # newly discovered finished fixture receives only official result data;
        # historical probabilities/quotes are never synthesized after kickoff.
        finalizados_para_archivo = []
        for partido in partidos:
            if not partido.get("es_finalizado"):
                continue
            anterior = historico_por_fixture.get(str(partido.get("fixture_id")))
            if isinstance(anterior, dict):
                partido["picks_valor"] = [
                    dict(pick) for pick in anterior.get("picks_valor", []) if isinstance(pick, dict)
                ]
                partido["predicciones"] = [
                    dict(snapshot) for snapshot in anterior.get("predicciones", []) if isinstance(snapshot, dict)
                ]
                partido["odds"] = anterior.get("odds", partido.get("odds", {}))
            else:
                partido["picks_valor"] = []
                partido["predicciones"] = []
                partido["odds"] = {}
                partido["clasificacion_observacion"] = "legacy_historica"
                partido["origen_registro"] = "resultado_oficial_retroactivo_sin_pronostico"
                partido["captura_prepartido_verificable"] = False
            liquidar_picks_finalizados(partido, partido.get("resultado_real"))
            finalizados_para_archivo.append(partido)
        if finalizados_para_archivo:
            persistencia_resultados_oficiales = _intentar_guardar_historico(
                finalizados_para_archivo, "final_results_archive",
            )

        # Reuse persistent pre-match prices across Vercel cold starts; fetch at most every three hours.
        # without an exact two-sided market the value comparison stays estimated.
        for partido in partidos:
            estado_corto = str(partido.get("estado_api") or partido.get("estado") or "").upper()
            if (
                partido.get("es_finalizado")
                or _fecha_local_partido(partido) < hoy.isoformat()
                or estado_corto not in {"NS", "TBD", "PROGRAMADO"}
            ):
                continue
            fixture_id = partido.get("fixture_id")
            if fixture_id is None:
                continue
            anterior = historico_por_fixture.get(str(fixture_id), {})
            cuotas_anteriores = anterior.get("odds") if isinstance(anterior, dict) else None
            if not partido.get("odds") and _cuotas_cache_vigente(cuotas_anteriores):
                partido["odds"] = cuotas_anteriores
            if _cuotas_cache_vigente(partido.get("odds")):
                continue
            cuotas = obtener_cuotas_fixture(fixture_id)
            if cuotas:
                partido["odds"] = cuotas
            elif not isinstance(partido.get("odds"), dict):
                partido["odds"] = {}
        partidos_activos = [
            partido for partido in partidos
            if not partido.get("es_finalizado") and _fecha_local_partido(partido) >= hoy.isoformat()
        ]
        total_picks = seleccionar_picks_dia(partidos_activos, historial_calibracion.get("partidos", []))
        datos["calibracion"] = {
            "muestras_verificadas_por_mercado": metricas_calibracion(
                historial_calibracion.get("partidos", []), datetime.now(timezone.utc),
            ),
            "mercados_con_calibracion_validada": sorted({
                str(pick.get("tipo"))
                for partido in partidos
                for pick in partido.get("picks_valor", [])
                if pick.get("calibracion_activa")
            }),
        }
        # New active fixtures are eligible only when this league has
        # demonstrated reliable provider-confirmed settlement coverage per market.
        cobertura_ligas = resumir_cobertura_ligas(historial_calibracion.get("partidos", []))
        for partido in partidos:
            elegible = bool(partido.get("es_finalizado")) or liga_elegible(partido, cobertura_ligas)
            partido["liga_elegible_datos_reales"] = elegible
            # Keep collecting pre-match evidence for configured leagues while they
            # build enough verified results to pass the public-data quality gate.
            partido["captura_habilitada"] = (
                bool(registrar_capturas)
                and not bool(partido.get("es_finalizado"))
                and _fecha_local_partido(partido) >= hoy.isoformat()
            )
            if not elegible and not partido.get("es_finalizado"):
                partido["mensaje"] = "Liga en validación: cobertura insuficiente de estadísticas finales confirmadas"
            if partido.get("captura_habilitada"):
                sombra = calcular_sombra_goles(partido, historial_calibracion.get("partidos", []))
                partido["modelos_sombra"] = [sombra] if sombra else []
        capturas_objetivo = bool(
            registrar_capturas
            and any(
                partido.get("captura_habilitada") and not partido.get("es_finalizado")
                for partido in partidos
            )
        )
        persistencia_completa = _intentar_guardar_historico(partidos, "board_and_snapshot_archive")
        if persistencia_completa and finalizados_para_archivo:
            persistencia_resultados_oficiales = True
        partidos_publicos = [
            partido for partido in partidos
            if partido.get("es_finalizado")
            or (_fecha_local_partido(partido) >= hoy.isoformat() and partido.get("liga_elegible_datos_reales"))
        ]
        for partido in partidos_publicos:
            partido.pop("captura_habilitada", None)
            partido.pop("captura_cierre_prepartido", None)
            partido.pop("minutos_antes_inicio_captura", None)
            partido.pop("liga_elegible_datos_reales", None)
            partido.pop("modelos_sombra", None)
        datos["partidos"] = partidos_publicos
        datos["picks_valor"] = [
            pick
            for partido in partidos_publicos
            for pick in partido.get("picks_valor", [])
            if not partido.get("es_finalizado")
        ]
        datos["picks_valor"].sort(
            key=lambda pick: pick["edge"] if pick.get("edge") is not None else -1.0,
            reverse=True,
        )
        datos["total_picks_valor"] = sum(1 for pick in datos["picks_valor"] if pick.get("tiene_valor"))
        datos["total_mercados_analizados"] = sum(len(partido.get("picks_valor", [])) for partido in partidos_publicos if not partido.get("es_finalizado"))
        datos["total_mercados_sin_valor"] = sum(1 for pick in datos["picks_valor"] if not pick.get("tiene_valor"))
        bajas_por_cobertura = sum(
            1 for pick in datos["picks_valor"] if pick.get("nivel_disponibilidad_datos") == "Baja"
        )
        datos["total_mercados_disponibilidad_baja"] = bajas_por_cobertura
        datos["total_mercados_confianza_baja"] = bajas_por_cobertura  # compatibilidad; mide cobertura, no precisión.
        datos["total_partidos_analizados"] = sum(1 for partido in partidos_publicos if not partido.get("es_finalizado"))
        datos["persistencia"] = {
            "historico_actualizado": bool(
                persistencia_completa or persistencia_resultados_oficiales is True
            ),
            "resultados_oficiales_persistidos": persistencia_resultados_oficiales,
            "capturas_prepartido_intentadas": capturas_objetivo,
            "capturas_prepartido_persistidas": bool(persistencia_completa) if capturas_objetivo else None,
            "evidencia_prospectiva_contabilizable": bool(persistencia_completa) if capturas_objetivo else None,
        }
        if persistencia_resultados_oficiales is False or (capturas_objetivo and not persistencia_completa):
            avisos = []
            if persistencia_resultados_oficiales is False:
                avisos.append("la actualización de los resultados oficiales no quedó guardada")
            if capturas_objetivo and not persistencia_completa:
                avisos.append("las capturas nuevas no se guardaron y no cuentan como evidencia prospectiva")
            datos["aviso_persistencia"] = "Los partidos se cargaron, pero " + "; además, ".join(avisos) + "."
        return datos
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise HistoryReadError("No se pudo procesar la cartelera y el histórico") from error


@app.get("/api/historico")
def obtener_historico(preview_case: Optional[str] = None) -> Dict[str, object]:
    if is_vercel_preview():
        if preview_case == "error":
            raise HTTPException(status_code=503, detail=preview_error_response("historico"))
        try:
            return preview_payload("historico", preview_case)
        except Exception:
            raise HTTPException(status_code=503, detail="Dataset congelado de Preview no disponible")
    ruta = _ruta_historico()
    payload, _ = read_history(ruta)
    if not isinstance(payload, dict) or not isinstance(payload.get("partidos"), list):
        raise HistoryReadError("El histórico no tiene el formato esperado")
    partidos = payload["partidos"]
    partidos = [
        p for p in partidos
        if isinstance(p, dict) and p.get("es_finalizado") and partido_en_liga_habilitada(p)
    ]
    partidos.sort(key=lambda p: str(p.get("fecha_local", p.get("fecha", ""))), reverse=True)
    picks = [
        pick
        for partido in partidos
        for pick in (partido.get("picks_valor") if isinstance(partido.get("picks_valor"), list) else [])
        if isinstance(pick, dict)
    ]
    liquidados_verificados = [
        p for p in picks
        if p.get("resultado_pick") in {"GANADO", "PERDIDO"}
        and p.get("resultado_estimado") is False
        and p.get("resultado_fuente") in {"API-Football", "API Football"}
    ]
    ganados = sum(1 for p in liquidados_verificados if p.get("resultado_pick") == "GANADO")
    partidos_legacy = [p for p in partidos if p.get("clasificacion_observacion") == "legacy_historica"]
    partidos_prospectivos = [p for p in partidos if p.get("clasificacion_observacion") == "prospectiva_verificable"]
    partidos_sin_clasificar = [
        p for p in partidos
        if p.get("clasificacion_observacion") not in {"legacy_historica", "prospectiva_verificable"}
    ]
    picks_por_partido = [
        (partido, pick)
        for partido in partidos
        for pick in (partido.get("picks_valor") if isinstance(partido.get("picks_valor"), list) else [])
        if isinstance(pick, dict)
    ]
    picks_liquidados = [
        (partido, pick) for partido, pick in picks_por_partido
        if pick.get("resultado_pick") in {"GANADO", "PERDIDO"}
    ]
    picks_pendientes = sum(1 for _, pick in picks_por_partido if pick.get("resultado_pick") not in {"GANADO", "PERDIDO"})
    picks_estimados = sum(1 for _, pick in picks_liquidados if pick.get("resultado_estimado") is True)
    ids_picks_verificados = {id(pick) for pick in liquidados_verificados}
    picks_no_verificados = sum(
        1 for _, pick in picks_liquidados
        if pick.get("resultado_estimado") is not True
        and id(pick) not in ids_picks_verificados
    )
    picks_legacy_confirmados = sum(
        1 for partido, pick in picks_liquidados
        if partido in partidos_legacy and id(pick) in ids_picks_verificados
    )
    partidos_publicos = []
    for partido in partidos:
        publico = {clave: valor for clave, valor in partido.items() if clave not in {"predicciones", "odds"}}
        partidos_publicos.append(publico)
    return {
        "partidos": partidos_publicos,
        "resumen": {
            "partidos": len(partidos),
            "picks_verificados": len(liquidados_verificados),
            "ganados": ganados,
            "perdidos": len(liquidados_verificados) - ganados,
            "porcentaje_acierto": round(100 * ganados / len(liquidados_verificados), 1) if liquidados_verificados else None,
            "picks_estimados": picks_estimados,
            "picks_pendientes": picks_pendientes,
            "picks_liquidados_sin_verificacion_oficial": picks_no_verificados,
            "partidos_legacy": len(partidos_legacy),
            "partidos_prospectivos_clasificados": len(partidos_prospectivos),
            "partidos_sin_clasificacion": len(partidos_sin_clasificar),
            "picks_legacy_confirmados": picks_legacy_confirmados,
            "nota": "Resultados globales descriptivos; incluyen filas legacy y no equivalen al rendimiento prospectivo. La evaluación prospectiva se presenta por separado en Control interno.",
        },
    }


@app.get("/api/cron/capturar-prepartido", include_in_schema=False)
def capturar_sugerencias_prepartido(
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> Dict[str, object]:
    """Capture a first forecast and a final pre-match snapshot without browser traffic."""
    if is_vercel_preview():
        raise HTTPException(status_code=503, detail={"code": "PREVIEW_CRON_DISABLED", "detail": "Las automatizaciones están bloqueadas en Preview."})
    request_id = _validar_cron(authorization)

    ahora = datetime.now(ZoneInfo("UTC"))
    hoy = ahora.astimezone(ZoneInfo("America/Bogota")).date()
    try:
        cartelera = obtener_cartelera_diaria(hoy, incluir_resultados=False)
        historial, _ = read_history(_ruta_historico())
    except Exception as error:
        raise _cron_http_error(error, request_id, "CAPTURE_PREPARATION_FAILED") from error

    archivados = historial.get("partidos", []) if isinstance(historial, dict) else []
    por_fixture = {
        str(item.get("fixture_id")): item
        for item in archivados
        if isinstance(item, dict) and item.get("fixture_id") is not None
    }
    cobertura = resumir_cobertura_ligas(archivados)
    candidatos = []
    cierres = 0
    for partido in cartelera:
        # The allowlist limits which competitions are collected. Eligibility only
        # controls public display, not whether pre-match evidence is recorded.
        if not isinstance(partido, dict):
            continue
        estado = str(partido.get("estado", "")).upper()
        if estado not in {"NS", "TBD", "PROGRAMADO"}:
            continue
        try:
            inicio = datetime.fromisoformat(str(partido.get("fecha", "")).replace("Z", "+00:00"))
            if inicio.tzinfo is None:
                inicio = inicio.replace(tzinfo=ZoneInfo("UTC"))
            minutos = (inicio.astimezone(ZoneInfo("UTC")) - ahora).total_seconds() / 60.0
        except (TypeError, ValueError):
            continue
        if minutos <= 0:
            continue

        anterior = por_fixture.get(str(partido.get("fixture_id")), {})
        predicciones = anterior.get("predicciones", []) if isinstance(anterior, dict) else []
        tipos = {
            str(snap.get("tipo_captura"))
            for snap in predicciones if isinstance(snap, dict) and snap.get("pre_partido") is True
        } if isinstance(predicciones, list) else set()
        if isinstance(predicciones, list) and any(
            isinstance(snap, dict) and snap.get("pre_partido") is True and not snap.get("tipo_captura")
            for snap in predicciones
        ):
            tipos.add("primera_sugerencia")
        necesita_primera = "primera_sugerencia" not in tipos
        necesita_cierre = minutos <= 20 and "cierre_prepartido_15m" not in tipos
        if not necesita_primera and not necesita_cierre:
            continue

        odds = obtener_cuotas_fixture(partido.get("fixture_id"), force=necesita_cierre or necesita_primera)
        partido["odds"] = odds
        partido["captura_habilitada"] = True
        partido["captura_cierre_prepartido"] = necesita_cierre
        partido["minutos_antes_inicio_captura"] = round(minutos, 1)
        if necesita_cierre:
            cierres += 1
        candidatos.append(partido)

    if candidatos:
        try:
            seleccionar_picks_dia(candidatos, archivados)
            for partido in candidatos:
                sombra = calcular_sombra_goles(partido, archivados)
                partido["modelos_sombra"] = [sombra] if sombra else []
            _guardar_historico(candidatos)
        except Exception as error:
            raise _cron_http_error(error, request_id, "CAPTURE_PERSISTENCE_FAILED") from error

    return {
        "ok": True,
        "correlation_id": request_id,
        "ejecutado_en": ahora.isoformat(timespec="seconds"),
        "partidos_en_cartelera": len(cartelera),
        "ligas_elegibles": sum(1 for dato in cobertura.values() if dato.get("elegible")),
        "capturas_nuevas": len(candidatos),
        "cierres_prepartido_15m": cierres,
        "cuotas_reales_pareadas": sum(
            1 for partido in candidatos
            for pick in partido.get("picks_valor", [])
            if isinstance(pick, dict) and pick.get("cuota_estimada") is False and pick.get("comparacion_estimada") is False
        ),
    }


@app.get("/api/cron/actualizar-partidos", include_in_schema=False)
def actualizar_partidos_automaticamente(
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> Dict[str, object]:
    """Refresh fixtures and persist settlements when no browser is open.

    Vercel Cron calls this endpoint on a schedule. The bearer token keeps the
    update route from being triggered by arbitrary public requests.
    """
    if is_vercel_preview():
        raise HTTPException(status_code=503, detail={"code": "PREVIEW_CRON_DISABLED", "detail": "Las automatizaciones están bloqueadas en Preview."})
    request_id = _validar_cron(authorization)

    try:
        datos = obtener_partidos_api(registrar_capturas=False)
    except Exception as error:
        raise _cron_http_error(error, request_id, "RESULT_UPDATE_FAILED") from error
    if datos.get("error_api"):
        provider_code = str(datos.get("error_code") or "API_PROVIDER_FAILURE")
        error = OperationalError(
            "api_football", provider_code, "No se completó la actualización oficial",
            retryable=provider_code in {"API_NETWORK_FAILURE", "API_TIMEOUT", "API_PROVIDER_5XX"},
        )
        raise _cron_http_error(error, request_id, "RESULT_UPDATE_FAILED")
    persistencia = datos.get("persistencia") if isinstance(datos, dict) else None
    if isinstance(persistencia, dict) and persistencia.get("resultados_oficiales_persistidos") is False:
        error = HistoryWriteError("No se persistieron los resultados oficiales consultados")
        raise _cron_http_error(error, request_id, "RESULT_HISTORY_PERSIST_FAILED")
    partidos = datos.get("partidos", []) if isinstance(datos, dict) else []
    finalizados = [
        partido for partido in partidos
        if isinstance(partido, dict) and partido.get("es_finalizado")
    ]
    picks = [
        pick for partido in partidos if isinstance(partido, dict)
        for pick in partido.get("picks_valor", []) if isinstance(pick, dict)
    ]
    return {
        "ok": True,
        "correlation_id": request_id,
        "ejecutado_en": datetime.now(ZoneInfo("America/Bogota")).isoformat(timespec="seconds"),
        "partidos_procesados": len(partidos),
        "partidos_finalizados": len(finalizados),
        "mercados_liquidados": sum(
            1 for pick in picks if pick.get("resultado_pick") in {"GANADO", "PERDIDO"}
        ),
        "error_api": False,
    }


@app.get("/api/cron/evaluar-modelo", include_in_schema=False)
def evaluar_modelo_automaticamente(
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> Dict[str, object]:
    """Recompute forward-only market metrics after fixtures/results are refreshed."""
    if is_vercel_preview():
        raise HTTPException(status_code=503, detail={"code": "PREVIEW_CRON_DISABLED", "detail": "Las automatizaciones están bloqueadas en Preview."})
    request_id = _validar_cron(authorization)
    informe = None
    partidos = []
    for intento in range(1, 5):
        try:
            historial, etag = read_history(_ruta_historico())
            partidos = historial.get("partidos", []) if isinstance(historial, dict) else []
            partidos = [
                partido for partido in partidos
                if isinstance(partido, dict) and partido_en_liga_habilitada(partido)
            ]
            informe = resumir_evidencia(partidos)
            informe["evaluado_en"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            informe["metodo"] = "Evaluación prospectiva: snapshot anterior al inicio, resultado oficial y cuota real de cierre cuando está disponible."
            contenido = dict(historial) if isinstance(historial, dict) else {"partidos": []}
            contenido["evaluacion_automatica"] = informe
            write_history(contenido, _ruta_historico(), expected_etag=etag)
            break
        except HistoryConflictError as error:
            if intento == 4:
                raise _cron_http_error(error, request_id, "EVALUATION_STORAGE_CONFLICT") from error
        except Exception as error:
            raise _cron_http_error(error, request_id, "EVALUATION_FAILED") from error
    return {
        "ok": True,
        "correlation_id": request_id,
        "evaluado_en": informe["evaluado_en"],
        "partidos_evaluados": len(partidos),
        "mercados_evaluados": len(informe.get("mercados", [])),
        "cierres_con_cuotas_reales": sum(
            int(item.get("n_picks_con_cuotas_reales") or 0)
            for item in informe.get("mercados", []) if isinstance(item, dict)
        ),
    }


class AnalisisCornersRequest(BaseModel):
    promedio_local: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["corners"], allow_inf_nan=False, strict=True)
    promedio_visitante: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["corners"], allow_inf_nan=False, strict=True)
    cuota_over_9_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)


class AnalisisGolesRequest(BaseModel):
    promedio_local_goles: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["goles"], allow_inf_nan=False, strict=True)
    promedio_visitante_goles: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["goles"], allow_inf_nan=False, strict=True)
    cuota_over_2_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)


class AnalisisTarjetasRequest(BaseModel):
    promedio_local_tarjetas: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tarjetas"], allow_inf_nan=False, strict=True)
    promedio_visitante_tarjetas: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tarjetas"], allow_inf_nan=False, strict=True)
    cuota_over_4_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)


class AnalisisTirosRequest(BaseModel):
    promedio_local_tiros: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tiros"], allow_inf_nan=False, strict=True)
    promedio_visitante_tiros: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tiros"], allow_inf_nan=False, strict=True)
    cuota_over_8_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)


class AnalisisPartidoCompletoRequest(BaseModel):
    local: str
    visitante: str
    promedio_local: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["corners"], allow_inf_nan=False, strict=True)
    promedio_visitante: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["corners"], allow_inf_nan=False, strict=True)
    cuota_over_9_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)
    promedio_local_goles: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["goles"], allow_inf_nan=False, strict=True)
    promedio_visitante_goles: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["goles"], allow_inf_nan=False, strict=True)
    cuota_over_2_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)
    promedio_local_tarjetas: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tarjetas"], allow_inf_nan=False, strict=True)
    promedio_visitante_tarjetas: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tarjetas"], allow_inf_nan=False, strict=True)
    cuota_over_4_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)
    promedio_local_tiros: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tiros"], allow_inf_nan=False, strict=True)
    promedio_visitante_tiros: float = Field(ge=0, le=MAX_PROMEDIO_POR_MERCADO["tiros"], allow_inf_nan=False, strict=True)
    cuota_over_8_5: float = Field(ge=CUOTA_MINIMA, allow_inf_nan=False, strict=True)

    @validator("local", pre=True)
    def normalizar_local(cls, valor):
        return normalizar_nombre_equipo(valor, "local")

    @validator("visitante", pre=True)
    def normalizar_visitante(cls, valor):
        return normalizar_nombre_equipo(valor, "visitante")

    @root_validator(skip_on_failure=True)
    def validar_equipos(cls, valores):
        validar_equipos_distintos(valores["local"], valores["visitante"])
        return valores


class CalcularKellyRequest(BaseModel):
    probabilidad: float = Field(ge=0, le=1)
    cuota: float = Field(gt=1)
    banco: float = Field(ge=0)
    fraccion_kelly: float = Field(default=0.25, ge=0, le=1)
    recomendacion: str = ""


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok", "project": "EDGE-LATAM"}


@app.post("/analizar-corners")
def analizar_corners_endpoint(request: AnalisisCornersRequest) -> Dict[str, Union[float, str]]:
    try:
        return analizar_corners(
            request.promedio_local,
            request.promedio_visitante,
            request.cuota_over_9_5,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/analizar-goles")
def analizar_goles_endpoint(request: AnalisisGolesRequest) -> Dict[str, Union[float, str]]:
    try:
        return analizar_goles(
            request.promedio_local_goles,
            request.promedio_visitante_goles,
            request.cuota_over_2_5,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/analizar-tarjetas")
def analizar_tarjetas_endpoint(request: AnalisisTarjetasRequest) -> Dict[str, Union[float, str]]:
    try:
        return analizar_tarjetas(
            request.promedio_local_tarjetas,
            request.promedio_visitante_tarjetas,
            request.cuota_over_4_5,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/analizar-tiros")
def analizar_tiros_endpoint(request: AnalisisTirosRequest) -> Dict[str, Union[float, str]]:
    try:
        return analizar_tiros(
            request.promedio_local_tiros,
            request.promedio_visitante_tiros,
            request.cuota_over_8_5,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/analizar-partido-completo")
def analizar_partido_completo_endpoint(
    request: AnalisisPartidoCompletoRequest,
) -> Dict[str, Union[str, list]]:
    """Calcula los cuatro mercados en memoria con entradas ya validadas."""
    try:
        mercados = [
            {
                "mercado": "Córners",
                "opcion": "Más de 9.5 córners",
                **analizar_corners(
                    request.promedio_local, request.promedio_visitante, request.cuota_over_9_5,
                ),
            },
            {
                "mercado": "Goles",
                "opcion": "Más de 2.5 goles",
                **analizar_goles(
                    request.promedio_local_goles,
                    request.promedio_visitante_goles,
                    request.cuota_over_2_5,
                ),
            },
            {
                "mercado": "Tarjetas",
                "opcion": "Más de 4.5 tarjetas",
                **analizar_tarjetas(
                    request.promedio_local_tarjetas,
                    request.promedio_visitante_tarjetas,
                    request.cuota_over_4_5,
                ),
            },
            {
                "mercado": "Tiros a Puerta",
                "opcion": "Más de 8.5 tiros a puerta",
                **analizar_tiros(
                    request.promedio_local_tiros,
                    request.promedio_visitante_tiros,
                    request.cuota_over_8_5,
                ),
            },
        ]
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"local": request.local, "visitante": request.visitante, "mercados": mercados}


@app.post("/calcular-kelly")
def calcular_kelly_endpoint(request: CalcularKellyRequest) -> Dict[str, float]:
    if request.recomendacion == "NO HAY VALOR":
        return {"stake_recomendado": 0.0, "porcentaje_banco": 0.0}
    try:
        return calcular_kelly(
            request.probabilidad,
            request.cuota,
            request.banco,
            request.fraccion_kelly,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
