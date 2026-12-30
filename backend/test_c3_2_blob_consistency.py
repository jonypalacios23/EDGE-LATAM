from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import api_quota
import api_football
import historico_storage
import main
from historico_storage import HistoryConflictError, HistoryReadError, PreviewStorageAccessError


class _Response:
    def __init__(self, status=200, body=b'{"partidos":[]}', headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {
            "X-Edge-Blob-ETag": '"origin-2"',
            "X-Edge-Blob-ETag-SHA256": hashlib.sha256(b'"origin-2"').hexdigest(),
            "X-Edge-Blob-Body-SHA256": hashlib.sha256(body).hexdigest(),
            "X-Edge-Blob-HEAD-Size": str(len(body)),
            "Content-Encoding": "identity",
            "Content-Length": str(len(body)),
        }

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size >= 0:
            return self._body[:size]
        return self._body


class _Opener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_production_history_read_uses_authenticated_origin_bridge_and_returns_etag():
    opener = _Opener(_Response())
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(historico_storage, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage.urllib.request, "build_opener", return_value=opener), \
         patch.object(historico_storage, "_blob_client", side_effect=AssertionError("Python SDK read in production")):
        body, etag = historico_storage.read_blob_consistently(historico_storage.BLOB_PATH)
    assert json.loads(body) == {"partidos": []}
    assert etag == '"origin-2"'
    request, timeout = opener.requests[0]
    assert request.full_url == historico_storage.INTERNAL_BLOB_READ_BRIDGE_URL
    assert request.method == "POST" and request.data == b""
    assert request.get_header("X-edge-blob-path") == historico_storage.BLOB_PATH
    assert request.get_header("Cache-control") == "no-store"
    assert request.get_header("Accept-encoding") == "identity"
    assert request.get_header("X-edge-correlation-id")
    assert request.get_header("Authorization") == "Bearer test-only"
    assert timeout == 12


def test_preview_blocks_bridge_before_network_or_client_creation():
    with patch.object(historico_storage, "is_vercel_preview", return_value=True), \
         patch.object(historico_storage.urllib.request, "build_opener", side_effect=AssertionError("network")), \
         patch.object(historico_storage, "_blob_client", side_effect=AssertionError("client")):
        try:
            historico_storage.read_blob_consistently(historico_storage.BLOB_PATH)
        except PreviewStorageAccessError as error:
            assert error.code == "PREVIEW_STORAGE_DISABLED"
        else:
            raise AssertionError("Preview debe bloquear Blob")


def test_un_404_generico_no_se_confunde_con_blob_ausente():
    from urllib.error import HTTPError
    failure = HTTPError("https://edge-latam.vercel.app/api/blob-read", 404, "Not Found", {}, None)
    failure.read = lambda size=-1: b'{"code":"DEPLOYMENT_NOT_FOUND"}'
    opener = _Opener(failure)
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(historico_storage, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage.urllib.request, "build_opener", return_value=opener):
        try:
            historico_storage.read_blob_consistently(historico_storage.BLOB_PATH)
        except HistoryReadError:
            pass
        else:
            raise AssertionError("Un 404 ajeno al Blob debe ser error de ruta")


def test_cambio_entre_head_y_get_es_error_de_lectura_inconsistente():
    from urllib.error import HTTPError
    failure = HTTPError("https://edge-latam.vercel.app/api/blob-read", 409, "Conflict", {}, None)
    failure.read = lambda size=-1: b'{"code":"BLOB_READ_CONCURRENT_CHANGE"}'
    opener = _Opener(failure)
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(historico_storage, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage.urllib.request, "build_opener", return_value=opener):
        try:
            historico_storage.read_blob_consistently(historico_storage.BLOB_PATH)
        except historico_storage.HistoryReadInconsistentError as error:
            assert error.code == "STORAGE_READ_INCONSISTENT"
        else:
            raise AssertionError("Un cambio durante la lectura debe rechazarse como inconsistencia")


def test_cuota_no_reserva_si_el_estado_cambia_durante_lectura():
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(api_quota, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage, "_blob_configured", return_value=True), \
         patch.object(historico_storage, "read_blob_consistently", side_effect=historico_storage.HistoryReadInconsistentError("changed")), \
         patch.object(api_quota, "_print_alerts"):
        storage, blob = api_quota._blob_parts()
        try:
            api_quota._read_blob(storage, blob)
        except Exception as error:
            assert getattr(error, "code", None) == "API_QUOTA_STATE_READ_INCONSISTENT"
        else:
            raise AssertionError("No debe reservar cuota sobre una lectura inconsistente")


def test_api_quota_uses_consistent_bridge_without_initializing_python_sdk_in_vercel():
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(api_quota, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage, "_blob_configured", return_value=True), \
         patch.object(historico_storage, "_blob_client", side_effect=AssertionError("Python SDK client")), \
         patch.object(historico_storage, "read_blob_consistently", return_value=(b'{"daily_reserved":9}', '"q-etag"')):
        storage, blob = api_quota._blob_parts()
        payload, etag = api_quota._read_blob(storage, blob)
    assert payload == {"daily_reserved": 9}
    assert etag == '"q-etag"'
    assert blob is None


def test_quota_reservation_rereads_origin_etag_after_concurrent_write():
    now = api_quota._utc_now()
    base = {"date_utc": now.date().isoformat(), "minute_epoch": int(now.timestamp()) // 60,
            "daily_reserved": 0, "minute_reserved": 0, "process_counts": {}, "alerts_sent": []}
    concurrent = dict(base)
    concurrent.update({"daily_reserved": 1, "minute_reserved": 1, "process_counts": {"other": 1}})
    reads = iter([(json.dumps(base).encode(), '"q-1"'), (json.dumps(concurrent).encode(), '"q-2"')])
    etags = []
    writes = iter([False, True])
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(api_quota, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage, "_blob_configured", return_value=True), \
         patch.object(historico_storage, "_blob_client", side_effect=AssertionError("Python SDK client")), \
         patch.object(historico_storage, "read_blob_consistently", side_effect=lambda _path: next(reads)), \
         patch.object(historico_storage, "write_blob_conditionally", side_effect=lambda _path, _data, etag: etags.append(etag) or next(writes)), \
         patch.object(api_quota, "_print_alerts"):
        api_quota.reserve_api_request("c3_2_test")
    assert etags == ['"q-1"', '"q-2"']


def test_write_adapter_preserves_etag_bytes_in_custom_header_and_fingerprint():
    opener = _Opener(_Response(body=b'{"partidos":[{"fixture_id":1}]}'))
    etag = '"opaque:exact,validator"'
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    with patch.dict(os.environ, env, clear=False), \
         patch.object(historico_storage, "is_vercel_preview", return_value=False), \
         patch.object(historico_storage.urllib.request, "build_opener", return_value=opener):
        assert historico_storage.write_blob_conditionally(
            historico_storage.BLOB_PATH, b'{"partidos":[]}', etag,
        ) is True
    request, _ = opener.requests[0]
    assert request.get_header("X-edge-blob-etag") == etag
    assert request.get_header("X-edge-blob-etag-sha256") == hashlib.sha256(etag.encode()).hexdigest()
    assert request.get_header("X-edge-blob-body-sha256") == hashlib.sha256(b'{"partidos":[]}').hexdigest()
    assert request.get_header("If-match") is None
    assert request.get_header("X-edge-blob-path") == historico_storage.BLOB_PATH


def test_read_adapter_rejects_etag_fingerprint_or_compression_mismatch():
    etag = '"origin-2"'
    bad_headers = [
        {"X-Edge-Blob-ETag": etag, "X-Edge-Blob-ETag-SHA256": "0" * 64,
         "X-Edge-Blob-Body-SHA256": hashlib.sha256(b'{"partidos":[]}').hexdigest(),
         "X-Edge-Blob-HEAD-Size": "14",
         "Content-Encoding": "identity", "Content-Length": "14"},
        {"X-Edge-Blob-ETag": etag, "X-Edge-Blob-ETag-SHA256": hashlib.sha256(etag.encode()).hexdigest(),
         "X-Edge-Blob-Body-SHA256": hashlib.sha256(b'{"partidos":[]}').hexdigest(),
         "X-Edge-Blob-HEAD-Size": "14",
         "Content-Encoding": "gzip", "Content-Length": "14"},
        {"X-Edge-Blob-ETag": etag, "X-Edge-Blob-ETag-SHA256": hashlib.sha256(etag.encode()).hexdigest(),
         "X-Edge-Blob-Body-SHA256": hashlib.sha256(b'{"partidos":[]}').hexdigest(),
         "X-Edge-Blob-HEAD-Size": "99",
         "Content-Encoding": "identity", "Content-Length": "14"},
    ]
    env = {"VERCEL": "1", "VERCEL_ENV": "production", "CRON_SECRET": "test-only"}
    for headers in bad_headers:
        opener = _Opener(_Response(body=b'{"partidos":[]}', headers=headers))
        with patch.dict(os.environ, env, clear=False), \
             patch.object(historico_storage, "is_vercel_preview", return_value=False), \
             patch.object(historico_storage.urllib.request, "build_opener", return_value=opener):
            try:
                historico_storage.read_blob_consistently(historico_storage.BLOB_PATH)
            except HistoryReadError:
                pass
            else:
                raise AssertionError("Se debe rechazar una respuesta alterada")


def test_final_result_is_archived_without_retroactive_pick_or_snapshot():
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    final = {
        "fixture_id": 9922001, "league_id": 239, "liga": "Primera A", "pais": "Colombia",
        "local_id": 1, "visitante_id": 2, "local": "DEMO LOCAL", "visitante": "DEMO VISITANTE",
        "fecha": yesterday, "estado": "FT", "estado_api": "FT", "es_finalizado": True,
        "resultado_real": {"estado": "finalizado", "estado_corto": "FT", "fuente": "API-Football",
                           "marcador_local": 2, "marcador_visitante": 1, "goles_local": 2, "goles_visitante": 1,
                           "corners_total": 10, "tarjetas_total": 4, "tiros_a_puerta_total": 5},
        "picks_valor": [], "predicciones": [],
    }
    archived = []

    def capture(rows):
        archived.append([dict(row) for row in rows])

    with patch.object(main, "obtener_cartelera_diaria", return_value=[dict(final)]), \
         patch.object(main, "read_history", return_value=({"partidos": []}, None)), \
         patch.object(main, "obtener_resultados_partidos", return_value=[]), \
         patch.object(main, "obtener_resultado_por_fixture_id", return_value=None), \
         patch.object(main, "obtener_cuotas_fixture", side_effect=AssertionError("odds on finished match")), \
         patch.object(main, "seleccionar_picks_dia", return_value=0) as select_picks, \
         patch.object(main, "_guardar_historico", side_effect=capture), \
         patch.object(main, "liga_elegible", return_value=True), \
         patch.object(main, "partido_en_liga_habilitada", return_value=True):
        response = main.obtener_partidos_api(registrar_capturas=False)

    select_picks.assert_called_once()
    assert select_picks.call_args.args[0] == []
    assert archived and archived[0][0]["fixture_id"] == 9922001
    archived_final = archived[0][0]
    assert archived_final["picks_valor"] == []
    assert archived_final["predicciones"] == []
    assert archived_final.get("origen_registro") == "resultado_oficial_retroactivo_sin_pronostico", archived_final
    assert archived_final["captura_prepartido_verificable"] is False
    assert response["partidos"][0]["marcador_final"] == "2-1"

    combined, changed = main._combinar_historico({"partidos": []}, [archived_final])
    assert changed is True
    assert combined["partidos"][0]["fixture_id"] == 9922001
    assert combined["partidos"][0]["picks_valor"] == []
    assert combined["partidos"][0]["predicciones"] == []


def test_archived_fixture_revalidation_prefers_stable_fixture_id():
    row = {
        "fixture": {"id": 40051, "date": "2026-12-28T20:00:00-05:00", "status": {"short": "FT", "elapsed": 90}},
        "teams": {"home": {"id": 31, "name": "Local"}, "away": {"id": 32, "name": "Visitante"}},
        "goals": {"home": 1, "away": 0}, "league": {"name": "Primera A"},
    }
    requests = []
    def fake_get(endpoint, params):
        requests.append((endpoint, dict(params)))
        return {"response": [row]}
    with patch.object(api_football, "_get_json", side_effect=fake_get), \
         patch.object(api_football, "_stats_for_fixture", return_value={"corners_total": 9, "tarjetas_total": 4, "tiros_a_puerta_total": 3}):
        results = api_football.obtener_resultados_partidos([{
            "fixture_id": 40051, "local_id": 31, "visitante_id": 32,
            "fecha": "2026-12-29T01:00:00+00:00", "season": 2026,
        }])
    assert len(results) == 1 and results[0]["fixture_id"] == 40051
    assert requests == [("fixtures", {"id": 40051})]


def _asgi_get(path):
    status = {}
    body = bytearray()
    messages = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            status["code"] = message["status"]
            status["headers"] = message.get("headers", [])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {"type": "http", "asgi": {"version": "3.0"}, "method": "GET", "path": path,
             "raw_path": path.encode(), "query_string": b"", "headers": [], "scheme": "http",
             "server": ("test", 80), "client": ("127.0.0.1", 1234),
             "root_path": "", "http_version": "1.1"}
    asyncio.run(main.app(scope, receive, send))
    return status, json.loads(body)


def test_history_read_failure_returns_correlated_503_instead_of_empty_history():
    with patch.object(main, "read_history", side_effect=HistoryReadError("hidden detail")):
        status, body = _asgi_get("/api/historico")
    assert status["code"] == 503
    assert body["detail"]["code"] == "STORAGE_READ_FAILED"
    assert body["detail"].get("correlation_id")
    assert "hidden detail" not in json.dumps(body)


def test_cas_conflict_does_not_block_public_board_and_marks_final_result_unpersisted():
    final = {
        "fixture_id": 9922002, "league_id": 239, "liga": "Primera A", "pais": "Colombia",
        "local_id": 1, "visitante_id": 2, "local": "DEMO LOCAL", "visitante": "DEMO VISITANTE",
        "fecha": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
        "estado": "FT", "estado_api": "FT", "es_finalizado": True,
        "resultado_real": {"estado": "finalizado", "estado_corto": "FT", "fuente": "API-Football",
                           "marcador_local": 2, "marcador_visitante": 1,
                           "corners_total": 10, "tarjetas_total": 4, "tiros_a_puerta_total": 5},
        "picks_valor": [], "predicciones": [],
    }
    with patch.object(main, "obtener_cartelera_diaria", return_value=[dict(final)]), \
         patch.object(main, "read_history", return_value=({"partidos": []}, '"fresh"')), \
         patch.object(main, "obtener_resultados_partidos", return_value=[]), \
         patch.object(main, "obtener_resultado_por_fixture_id", return_value=None), \
         patch.object(main, "seleccionar_picks_dia", return_value=0), \
         patch.object(main, "_guardar_historico", side_effect=HistoryConflictError("stale ETag")), \
         patch.object(main, "liga_elegible", return_value=True), \
         patch.object(main, "partido_en_liga_habilitada", return_value=True):
        response = main.obtener_partidos_api(registrar_capturas=True)

    assert len(response["partidos"]) == 1
    assert response["partidos"][0]["fixture_id"] == 9922002
    assert response["persistencia"]["resultados_oficiales_persistidos"] is False
    assert response["aviso_persistencia"]
    assert response["persistencia"]["evidencia_prospectiva_contabilizable"] is None


def test_capture_conflict_keeps_board_visible_but_never_claims_prospective_evidence():
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    scheduled = {
        "fixture_id": 9922004, "league_id": 239, "liga": "Primera A", "pais": "Colombia",
        "local_id": 1, "visitante_id": 2, "local": "DEMO LOCAL", "visitante": "DEMO VISITANTE",
        "fecha": tomorrow, "estado": "NS", "picks_valor": [], "predicciones": [],
        "odds": {},
    }
    with patch.object(main, "obtener_cartelera_diaria", return_value=[dict(scheduled)]), \
         patch.object(main, "read_history", return_value=({"partidos": []}, '"fresh"')), \
         patch.object(main, "obtener_resultados_partidos", return_value=[]), \
         patch.object(main, "obtener_cuotas_fixture", return_value={}), \
         patch.object(main, "seleccionar_picks_dia", return_value=0), \
         patch.object(main, "_guardar_historico", side_effect=HistoryConflictError("stale ETag")), \
         patch.object(main, "liga_elegible", return_value=True), \
         patch.object(main, "partido_en_liga_habilitada", return_value=True):
        response = main.obtener_partidos_api(registrar_capturas=True)

    assert len(response["partidos"]) == 1
    assert response["persistencia"]["capturas_prepartido_intentadas"] is True
    assert response["persistencia"]["capturas_prepartido_persistidas"] is False
    assert response["persistencia"]["evidencia_prospectiva_contabilizable"] is False
    assert "las capturas nuevas no se guardaron" in response["aviso_persistencia"]


def test_refresh_consultado_en_solo_no_provoca_escritura_del_historico():
    partido = {
        "fixture_id": 9922003, "league_id": 239, "liga": "Primera A", "pais": "Colombia",
        "local_id": 1, "visitante_id": 2, "local": "DEMO LOCAL", "visitante": "DEMO VISITANTE",
        "fecha": "2026-12-28T14:00:00+00:00", "estado": "FINALIZADO", "es_finalizado": True,
        "marcador_final": "1-0", "resultado_real": {"estado": "finalizado", "estado_corto": "FT",
        "fuente": "API-Football", "marcador_local": 1, "marcador_visitante": 0,
        "corners_total": 9, "tarjetas_total": 3, "tiros_a_puerta_total": 4,
        "consultado_en": "2026-12-28T20:00:00+00:00"},
        "picks_valor": [], "predicciones": [], "odds": {},
    }
    inicial, cambio = main._combinar_historico({"partidos": []}, [partido])
    assert cambio is True
    refreshed = dict(partido)
    refreshed["resultado_real"] = dict(partido["resultado_real"], consultado_en="2026-12-29T20:00:00+00:00")
    combinado, cambio = main._combinar_historico(inicial, [refreshed])
    assert cambio is False
    assert combinado == inicial


def test_frontend_displays_persistence_warning_returned_with_the_board():
    source = (Path(main.__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "datos.aviso_persistencia" in source
    assert 'avisoPersistencia.setAttribute("role", "status")' in source
    assert "avisoPersistencia.textContent = datos.aviso_persistencia" in source


def test_public_board_storage_failure_is_correlated_and_does_not_return_fake_empty_success():
    with patch.object(main, "obtener_cartelera_diaria", return_value=[]) as provider, \
         patch.object(main, "obtener_resultados_partidos", return_value=[]), \
         patch.object(main, "read_history", side_effect=HistoryReadError("private storage detail")):
        status, body = _asgi_get("/api/partidos")
    assert status["code"] == 503
    assert body["detail"]["code"] == "STORAGE_READ_FAILED"
    assert body["detail"].get("correlation_id")
    assert "private storage detail" not in json.dumps(body)
    provider.assert_not_called()


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_") and callable(value)]
    for test_case in tests:
        test_case()
        print("✅ PASÓ - {}".format(test_case.__name__))
    print("C3.3 history recovery: {}/{} pruebas pasaron".format(len(tests), len(tests)))
