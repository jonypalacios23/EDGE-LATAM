from __future__ import annotations

import json
import os
import tempfile
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import api_football
import api_quota
import historico_storage
import main
from historico_storage import HistoryConfigurationError, HistoryConflictError, HistoryReadError
from operation_errors import OperationalError, SnapshotIntegrityConflict


def _nuevo_partido(fixture_id: int) -> dict:
    return {
        "fixture_id": fixture_id,
        "fecha": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
        "local": "Local {}".format(fixture_id),
        "visitante": "Visitante {}".format(fixture_id),
        "picks_valor": [{
            "tipo": "corners_over_8_5", "probabilidad_base": 0.61,
            "probabilidad_real": 0.61, "tiene_valor": True,
        }],
    }


class _BlobMissing(Exception):
    pass


class _FakeBlob:
    BlobNotFoundError = _BlobMissing

    def __init__(self):
        self.put_calls = []
        self.read_error = None

    def get_blob(self, path, access="private"):
        if self.read_error:
            raise self.read_error
        raise self.BlobNotFoundError()

    def put_blob(self, path, body, **kwargs):
        self.put_calls.append((path, body, kwargs))


def test_blob_ausente_es_lectura_sin_bootstrap():
    fake = _FakeBlob()
    with patch.object(historico_storage, "_blob_configured", return_value=True), \
         patch.object(historico_storage, "_blob_client", return_value=fake):
        payload, etag = historico_storage.read_history(Path("/missing/local-history.json"))
    assert payload == {"partidos": []}
    assert etag is None
    assert fake.put_calls == []
    with patch.object(historico_storage, "_blob_configured", return_value=True), \
         patch.object(historico_storage, "write_blob_conditionally", return_value=True) as write:
        historico_storage.write_history({"partidos": [{"fixture_id": 77}]}, expected_etag=None)
    write.assert_called_once()
    assert write.call_args.args[0] == historico_storage.BLOB_PATH
    assert write.call_args.args[2] is None
    assert fake.put_calls == []


def test_error_lectura_impide_cualquier_escritura():
    with patch.object(main, "_ruta_historico", return_value=Path("unused.json")), \
         patch.object(main, "read_history", side_effect=HistoryReadError("read failed")), \
         patch.object(main, "write_history") as write:
        try:
            main._guardar_historico([_nuevo_partido(7001)])
        except HistoryReadError:
            pass
        else:
            raise AssertionError("El error de lectura debía propagarse")
    write.assert_not_called()


def test_error_escritura_se_propaga_al_llamador():
    with patch.object(main, "_ruta_historico", return_value=Path("unused.json")), \
         patch.object(main, "read_history", return_value=({"partidos": []}, "etag-1")), \
         patch.object(main, "write_history", side_effect=historico_storage.HistoryWriteError("write failed")):
        try:
            main._guardar_historico([_nuevo_partido(7005)])
        except historico_storage.HistoryWriteError:
            pass
        else:
            raise AssertionError("El error de escritura debía propagarse")


def test_vercel_sin_blob_no_cae_a_archivo_local():
    with patch.object(historico_storage, "_blob_configured", return_value=False), \
         patch.dict(os.environ, {"VERCEL": "1"}):
        for operacion in (
            lambda: historico_storage.read_history(Path("/irrelevante.json")),
            lambda: historico_storage.write_history({"partidos": []}, Path("/irrelevante.json")),
        ):
            try:
                operacion()
            except HistoryConfigurationError as error:
                assert error.code == "CONFIG_BLOB_TOKEN_MISSING"
            else:
                raise AssertionError("Vercel no debe caer a persistencia local efímera")


def test_conflicto_etag_relee_combina_y_reintenta_sin_perder_filas():
    first = {"fixture_id": 7001, "legacy_marker": "original"}
    concurrent = {"fixture_id": 7002, "legacy_marker": "concurrente"}
    reads = iter([
        ({"partidos": [first]}, "etag-1"),
        ({"partidos": [first, concurrent]}, "etag-2"),
    ])
    writes = []

    def fake_write(payload, path, expected_etag=None):
        writes.append((payload, expected_etag))
        if len(writes) == 1:
            raise HistoryConflictError("conflict")

    with patch.object(main, "_ruta_historico", return_value=Path("unused.json")), \
         patch.object(main, "read_history", side_effect=lambda _path: next(reads)), \
         patch.object(main, "write_history", side_effect=fake_write):
        main._guardar_historico([_nuevo_partido(7003)])

    assert len(writes) == 2
    assert writes[0][1] == "etag-1" and writes[1][1] == "etag-2"
    ids = [row["fixture_id"] for row in writes[1][0]["partidos"]]
    assert ids == [7001, 7002, 7003]
    assert writes[1][0]["partidos"][0]["legacy_marker"] == "original"
    assert writes[1][0]["partidos"][1]["legacy_marker"] == "concurrente"


def test_captura_repetida_no_duplica_snapshot_y_no_mutacion_original():
    partido = _nuevo_partido(7004)
    original_probability = partido["picks_valor"][0]["probabilidad_base"]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "history.json"
        with patch.dict(os.environ, {"EDGE_HISTORY_FILE": str(path)}):
            main._guardar_historico([partido])
            main._guardar_historico([partido])
        rows = json.loads(path.read_text(encoding="utf-8"))["partidos"]
    assert len(rows) == 1
    assert len(rows[0]["predicciones"]) == 1
    assert rows[0]["picks_valor"][0]["probabilidad_base"] == original_probability
    assert partido["picks_valor"][0]["probabilidad_base"] == original_probability


def test_snapshot_mismo_id_y_contenido_inmutable_es_idempotente_ignora_metadata():
    partido = _nuevo_partido(7006)
    capturado = datetime.now(timezone.utc) - timedelta(minutes=2)
    original = main.crear_snapshot(partido, ahora=capturado)
    repetido = main.crear_snapshot(partido, ahora=capturado + timedelta(seconds=30))
    assert original["snapshot_id"] == repetido["snapshot_id"]
    assert original["capturado_en"] != repetido["capturado_en"]
    match = dict(partido, captura_habilitada=True)
    previo = {
        "fixture_id": partido["fixture_id"], "fecha": partido["fecha"],
        "local": partido["local"], "visitante": partido["visitante"],
        "picks_valor": partido["picks_valor"], "predicciones": [original],
    }
    merged, _ = main._combinar_historico({"partidos": [previo]}, [match])
    assert len(merged["partidos"][0]["predicciones"]) == 1
    assert merged["partidos"][0]["predicciones"][0] == original


def test_snapshot_mismo_id_contenido_distinto_es_conflicto_y_preserva_original():
    partido = _nuevo_partido(7007)
    partido["captura_habilitada"] = True
    original = main.crear_snapshot(partido)
    conflictivo = copy.deepcopy(original)
    conflictivo["mercados"][0]["probabilidad_modelo"] = 0.99
    anterior = {
        "fixture_id": partido["fixture_id"], "fecha": partido["fecha"],
        "local": partido["local"], "visitante": partido["visitante"],
        "picks_valor": partido["picks_valor"], "predicciones": [conflictivo],
    }
    before = copy.deepcopy(anterior)
    try:
        main._combinar_historico({"partidos": [anterior]}, [partido])
    except SnapshotIntegrityConflict as error:
        assert error.code == "SNAPSHOT_ID_CONTENT_CONFLICT"
        assert error.status_code == 409
    else:
        raise AssertionError("El mismo ID con evidencia distinta debe ser conflicto")
    assert anterior == before


def test_conflicto_snapshot_impide_escritura_de_historico():
    partido = _nuevo_partido(7008)
    partido["captura_habilitada"] = True
    snapshot = main.crear_snapshot(partido)
    snapshot["mercados"][0]["probabilidad_modelo"] = 0.99
    historial = {
        "partidos": [{
            "fixture_id": partido["fixture_id"], "fecha": partido["fecha"],
            "local": partido["local"], "visitante": partido["visitante"],
            "picks_valor": partido["picks_valor"], "predicciones": [snapshot],
        }]
    }
    with patch.object(main, "_ruta_historico", return_value=Path("unused.json")), \
         patch.object(main, "read_history", return_value=(historial, "etag-1")), \
         patch.object(main, "write_history") as write:
        try:
            main._guardar_historico([partido])
        except SnapshotIntegrityConflict as error:
            assert error.code == "SNAPSHOT_ID_CONTENT_CONFLICT"
        else:
            raise AssertionError("El conflicto debe propagarse al guardado")
    write.assert_not_called()


def test_proveedor_403_y_429_clasificados_sin_cuerpo_o_secreto():
    api_quota.reset_memory_state_for_tests()
    with patch.object(api_football, "_headers", return_value={"x-apisports-key": "not-logged"}), \
         patch.object(api_football, "urlopen", side_effect=HTTPError("https://example.invalid", 403, "forbidden", {}, None)):
        try:
            api_football._get_json_original("fixtures", {"date": "2026-12-26"})
        except OperationalError as error:
            assert error.code == "API_AUTH_INVALID"
            assert "not-logged" not in str(error)
        else:
            raise AssertionError("Se esperaba error de autenticación")

    with patch.object(api_football, "_headers", return_value={"x-apisports-key": "not-logged"}), \
         patch.object(api_football, "urlopen", side_effect=HTTPError("https://example.invalid", 429, "quota", {}, None)):
        try:
            api_football._get_json_original("fixtures", {"date": "2026-12-26"})
        except OperationalError as error:
            assert error.code == "API_QUOTA_EXHAUSTED"
            assert error.retryable is False
        else:
            raise AssertionError("Se esperaba error de cuota")


def test_proveedor_503_timeout_conexion_perdida_y_configuracion():
    api_quota.reset_memory_state_for_tests()
    for status, expected_code, retryable in (
        (503, "API_PROVIDER_5XX", True),
        (403, "API_AUTH_INVALID", False),
    ):
        with patch.object(api_football, "_headers", return_value={"x-apisports-key": "hidden"}), \
             patch.object(api_football, "urlopen", side_effect=HTTPError("https://example.invalid", status, "err", {}, None)):
            try:
                api_football._get_json_original("fixtures", {})
            except OperationalError as error:
                assert error.code == expected_code
                assert error.retryable is retryable
            else:
                raise AssertionError("Se esperaba error HTTP {}".format(status))

    for exception, expected_code in (
        (TimeoutError("timeout"), "API_TIMEOUT"),
        (URLError("offline"), "API_NETWORK_FAILURE"),
    ):
        with patch.object(api_football, "_headers", return_value={"x-apisports-key": "hidden"}), \
             patch.object(api_football, "urlopen", side_effect=exception):
            try:
                api_football._get_json_original("fixtures", {})
            except OperationalError as error:
                assert error.code == expected_code
                assert error.retryable is True
            else:
                raise AssertionError("Se esperaba error {}".format(expected_code))

    with patch.object(api_football, "_load_api_key", return_value=None):
        try:
            api_football._headers()
        except OperationalError as error:
            assert error.code == "CONFIG_API_KEY_MISSING"
            assert error.retryable is False
        else:
            raise AssertionError("Se esperaba configuración ausente")


def test_error_persistencia_blob_se_propaga_y_conflicto_se_distingue():
    cases = ((historico_storage.HistoryWriteError("disk"), "STORAGE_WRITE_FAILED"),
             (False, "STORAGE_ETAG_CONFLICT"))
    for result, expected in cases:
        with patch.object(historico_storage, "_blob_configured", return_value=True), \
             patch.object(historico_storage, "write_blob_conditionally", return_value=result if result is False else None, \
                          side_effect=None if result is False else result):
            try:
                historico_storage.write_history({"partidos": []}, expected_etag="etag-1")
            except Exception as error:
                assert getattr(error, "code", None) == expected
            else:
                raise AssertionError("Se esperaba error de persistencia")


def test_adaptador_condicional_python_autentica_y_transmite_etag_sin_exponerlo():
    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    captured = []

    def _urlopen(request, timeout):
        captured.append((request, timeout))
        return _Response()

    with patch.dict(os.environ, {
        "VERCEL": "1", "VERCEL_ENV": "production", "VERCEL_URL": "edge-latam.vercel.app",
        "CRON_SECRET": "internal-test-secret",
    }, clear=False), patch.object(historico_storage.urllib.request, "urlopen", side_effect=_urlopen):
        assert historico_storage.write_blob_conditionally(
            historico_storage.BLOB_PATH, b'{"partidos":[]}', '"etag-1"'
        ) is True

    request, timeout = captured[0]
    assert request.full_url == "https://edge-latam.vercel.app/api/blob-write"
    assert request.get_method() == "POST"
    assert request.data == b'{"partidos":[]}'
    assert request.get_header("Authorization") == "Bearer internal-test-secret"
    assert request.get_header("If-match") == '"etag-1"'
    assert request.get_header("X-edge-blob-path") == historico_storage.BLOB_PATH
    assert timeout == 12


def test_adaptador_condicional_no_envia_secreto_a_host_ajeno_y_falla_cerrado():
    with patch.dict(os.environ, {
        "VERCEL": "1", "VERCEL_ENV": "production", "VERCEL_URL": "attacker.example",
        "CRON_SECRET": "internal-test-secret",
    }, clear=False), patch.object(historico_storage.urllib.request, "urlopen") as urlopen:
        try:
            historico_storage.write_blob_conditionally(historico_storage.BLOB_PATH, b"{}", None)
        except historico_storage.HistoryConfigurationError:
            pass
        else:
            raise AssertionError("El host de retorno debe quedar limitado a Vercel HTTPS")
    urlopen.assert_not_called()


def test_adaptador_condicional_mapea_412_a_conflicto_sin_reintento():
    error = HTTPError("https://edge-latam.vercel.app/api/blob-write", 412, "conflict", {}, None)
    with patch.dict(os.environ, {
        "VERCEL": "1", "VERCEL_ENV": "production", "VERCEL_URL": "edge-latam.vercel.app",
        "CRON_SECRET": "internal-test-secret",
    }, clear=False), patch.object(historico_storage.urllib.request, "urlopen", side_effect=error) as urlopen:
        assert historico_storage.write_blob_conditionally(historico_storage.BLOB_PATH, b"{}", '"old"') is False
    urlopen.assert_called_once()


def test_evaluacion_independiente_puede_usar_historial_existente():
    history = {"partidos": []}
    with patch.object(main, "_validar_cron", return_value="test-correlation"), \
         patch.object(main, "read_history", return_value=(history, "etag-1")), \
         patch.object(main, "partido_en_liga_habilitada", return_value=True), \
         patch.object(main, "write_history") as write:
        result = main.evaluar_modelo_automaticamente("Bearer test")
    assert result["ok"] is True
    write.assert_called_once()


def test_actualizacion_programada_no_crea_snapshots():
    response = {
        "error_api": False,
        "partidos": [{"es_finalizado": False, "picks_valor": []}],
    }
    with patch.object(main, "_validar_cron", return_value="test-correlation"), \
         patch.object(main, "obtener_partidos_api", return_value=response) as update:
        result = main.actualizar_partidos_automaticamente("Bearer test")
    update.assert_called_once_with(registrar_capturas=False)
    assert result["ok"] is True


def test_workflow_tiene_jobs_independientes_y_no_se_activa_en_pr():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/evaluacion-automatica.yml"
    workflow = path.read_text(encoding="utf-8")
    jobs = workflow.split("jobs:", 1)[1]
    assert "  capture:" in jobs and "  update-results:" in jobs and "  evaluate:" in jobs
    assert "needs:" not in jobs
    assert "pull_request:" not in workflow
    assert '"*/15 * * * *"' in workflow
    assert "authorize_production:" in workflow
    assert "default: false" in workflow
    assert workflow.count("vars.EDGE_AUTOMATIONS_ENABLED == 'true'") == 3
    assert workflow.count("inputs.authorize_production == true") == 3
    vercel = (Path(__file__).resolve().parents[1] / "vercel.json").read_text(encoding="utf-8")
    assert '"crons"' not in vercel


def ejecutar():
    pruebas = [
        test_blob_ausente_es_lectura_sin_bootstrap,
        test_error_lectura_impide_cualquier_escritura,
        test_error_escritura_se_propaga_al_llamador,
        test_vercel_sin_blob_no_cae_a_archivo_local,
        test_conflicto_etag_relee_combina_y_reintenta_sin_perder_filas,
        test_captura_repetida_no_duplica_snapshot_y_no_mutacion_original,
        test_snapshot_mismo_id_y_contenido_inmutable_es_idempotente_ignora_metadata,
        test_snapshot_mismo_id_contenido_distinto_es_conflicto_y_preserva_original,
        test_conflicto_snapshot_impide_escritura_de_historico,
        test_proveedor_403_y_429_clasificados_sin_cuerpo_o_secreto,
        test_proveedor_503_timeout_conexion_perdida_y_configuracion,
        test_error_persistencia_blob_se_propaga_y_conflicto_se_distingue,
        test_adaptador_condicional_python_autentica_y_transmite_etag_sin_exponerlo,
        test_adaptador_condicional_no_envia_secreto_a_host_ajeno_y_falla_cerrado,
        test_adaptador_condicional_mapea_412_a_conflicto_sin_reintento,
        test_evaluacion_independiente_puede_usar_historial_existente,
        test_actualizacion_programada_no_crea_snapshots,
        test_workflow_tiene_jobs_independientes_y_no_se_activa_en_pr,
    ]
    aprobadas = 0
    for prueba in pruebas:
        prueba()
        aprobadas += 1
        print("✅ PASÓ - {}".format(prueba.__name__))
    print("Automatizaciones seguras: {}/{} pruebas pasaron".format(aprobadas, len(pruebas)))


if __name__ == "__main__":
    ejecutar()
