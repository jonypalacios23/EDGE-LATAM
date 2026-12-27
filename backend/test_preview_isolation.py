"""Offline acceptance tests for the frozen, fail-closed Vercel Preview."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from unittest.mock import patch

import api_football
import api_quota
import historico_storage
import main
import preview_mode
from fastapi import HTTPException
from operation_errors import OperationalError


def _preview_env():
    return patch.dict(os.environ, {
        "VERCEL_ENV": "preview",
        "VERCEL": "1",
        "API_FOOTBALL_KEY": "simulated-production-key-must-never-be-read",
        "API_AUTOMATIONS_PREVIEW_ENABLED": "true",
        "CRON_SECRET": "simulated-production-cron-secret",
        "BLOB_READ_WRITE_TOKEN": "simulated-production-blob-token",
        "EDGE_ADMIN_TOKEN": "simulated-production-admin-token",
    })


def test_preview_provider_blocks_before_key_quota_or_network_even_with_override():
    api_football._ODDS_CACHE[12345] = (api_football.time.monotonic(), {"cached": True}, True)
    with _preview_env(), \
         patch.object(api_football, "_load_api_key", side_effect=AssertionError("key read")) as key_reader, \
         patch.object(api_football, "urlopen", side_effect=AssertionError("network")) as network, \
         patch.object(api_football, "reserve_api_request", side_effect=AssertionError("quota")) as reserve:
        for operation in (
            lambda: api_football._headers(),
            lambda: api_football._get_json("fixtures", {"date": "2026-12-26"}),
            lambda: api_football.obtener_cuotas_fixture(12345),
            lambda: api_football.obtener_resultados_partidos([{"local_id": 1, "visitante_id": 2}]),
            lambda: api_football.obtener_resultado_por_fixture_id(12345),
        ):
            try:
                operation()
            except OperationalError as error:
                assert error.code == "PREVIEW_PROVIDER_DISABLED"
            else:
                raise AssertionError("Preview debe bloquear todo acceso al proveedor")
        key_reader.assert_not_called()
        network.assert_not_called()
        reserve.assert_not_called()


def test_preview_quota_guard_never_reserves_or_touches_blob_even_with_override():
    class FakeBlob:
        calls = []

        def get_blob(self, *args, **kwargs):
            self.calls.append("get_blob")

        def put_blob(self, *args, **kwargs):
            self.calls.append("put_blob")

    blob = FakeBlob()
    with _preview_env(), patch.object(api_quota, "_blob_parts", side_effect=AssertionError("Blob client initialized")) as blob_parts:
        operations = (
            api_quota.reserve_api_request,
            lambda: api_quota.record_response_headers({}),
            lambda: api_quota._read_blob(object(), blob),
            lambda: api_quota._write_blob(blob, {}, None),
        )
        for operation in operations:
            try:
                operation()
            except OperationalError as error:
                assert error.code in {"API_QUOTA_PREVIEW_DISABLED", "PREVIEW_STORAGE_DISABLED"}
            else:
                raise AssertionError("Preview debe bloquear consumo/registro de cuota")
        blob_parts.assert_not_called()
    assert blob.calls == []


def test_preview_storage_rejects_reads_writes_clients_and_env_before_any_io():
    payload = {"partidos": [{"fixture_id": "must-remain-original"}]}
    with _preview_env(), \
         patch.object(historico_storage, "_load_root_env", wraps=historico_storage._load_root_env) as env_loader, \
         patch.object(historico_storage, "_blob_client", wraps=historico_storage._blob_client) as client:
        assert historico_storage._blob_configured() is False
        for operation in (
            lambda: historico_storage.read_history(Path("/never-read.json")),
            lambda: historico_storage.write_history(payload, Path("/never-write.json")),
            historico_storage._blob_client,
            historico_storage._load_root_env,
        ):
            try:
                operation()
            except historico_storage.PreviewStorageAccessError as error:
                assert error.code == "PREVIEW_STORAGE_DISABLED"
            else:
                raise AssertionError("Preview debe rechazar acceso al almacenamiento")
        # The explicit direct-call check reaches the guard once; it must fail
        # before the guarded function reads .env.
        assert env_loader.call_count == 1
        assert client.call_count == 1  # explicit guard-only direct-call check above
    assert payload == {"partidos": [{"fixture_id": "must-remain-original"}]}


def test_public_routes_serve_only_frozen_data_and_admin_demo_needs_no_real_token():
    with _preview_env(), \
         patch.object(main, "obtener_cartelera_diaria", side_effect=AssertionError("provider")), \
         patch.object(main, "obtener_resultados_partidos", side_effect=AssertionError("provider")), \
         patch.object(main, "read_history", side_effect=AssertionError("history")), \
         patch.object(main, "_guardar_historico", side_effect=AssertionError("write")), \
         patch.object(main, "_load_root_env", side_effect=AssertionError("credentials")):
        board = main.obtener_partidos_api()
        history = main.obtener_historico()
        today = main.obtener_partidos_hoy()
        admin = main.obtener_metricas_admin()
    assert len(board["partidos"]) == 3
    assert len(history["partidos"]) == 2
    assert len(today["partidos"]) == 3
    assert len(admin["mercados"]) == 7
    assert admin["preview"]["version"] == "demo-1.0.1"
    assert board["preview"]["nature"] == "synthetic"


def test_every_cron_is_blocked_before_authentication_or_dependencies():
    with _preview_env(), patch.object(main, "_validar_cron", side_effect=AssertionError("auth checked")) as auth:
        operations = (
            lambda: main.capturar_sugerencias_prepartido("Bearer valid-secret"),
            lambda: main.actualizar_partidos_automaticamente("Bearer valid-secret"),
            lambda: main.evaluar_modelo_automaticamente("Bearer valid-secret"),
        )
        for operation in operations:
            try:
                operation()
            except HTTPException as error:
                assert error.status_code == 503
                assert error.detail["code"] == "PREVIEW_CRON_DISABLED"
            else:
                raise AssertionError("Cron debe estar bloqueado en Preview")
        auth.assert_not_called()


def test_frozen_dataset_is_detached_immutable_and_supports_empty_and_error_states():
    initial = preview_mode.preview_payload("partidos")
    original = copy.deepcopy(initial)
    initial["partidos"].clear()
    initial["partidos"].append({"local": "mutación externa"})
    repeated = preview_mode.preview_payload("partidos")
    assert repeated == original
    assert len(preview_mode.preview_payload("partidos_hoy")["partidos"]) == 3
    assert preview_mode.preview_payload("partidos", "empty")["partidos"] == []
    assert preview_mode.preview_payload("historico", "empty")["resumen"]["partidos"] == 0
    assert preview_mode.preview_error_response("partidos")["code"] == "PREVIEW_SIMULATED_READ_ERROR"


def test_dataset_covers_scheduled_live_final_markets_and_separated_history():
    data = preview_mode.preview_payload("partidos")
    matches = data["partidos"]
    assert {match["estado_api"] for match in matches} >= {"NS", "HT", "FT"}
    assert all(len(match["picks_valor"]) == 5 for match in matches)
    assert any(pick["tiene_valor"] for match in matches for pick in match["picks_valor"])
    assert any(not pick["tiene_valor"] for match in matches for pick in match["picks_valor"])
    history = preview_mode.preview_payload("historico")["partidos"]
    assert {match["clasificacion_observacion"] for match in history} == {
        "prospectiva_demo_no_evaluable", "legacy_historica",
    }


def test_admin_html_and_home_are_branded_and_navigation_is_relative():
    html = "<html><head><!-- EDGE_PREVIEW_BOOTSTRAP --></head><body><!-- EDGE_PREVIEW_BANNER --></body></html>"
    decorated = preview_mode.decorate_preview_html(html)
    assert preview_mode.PREVIEW_LABEL in decorated
    assert "demo-1.0.1" in decorated
    source = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'href="/admin"' in source
    assert "https://edge-latam.vercel.app" not in source
    config = json.loads((Path(__file__).resolve().parents[1] / "vercel.json").read_text(encoding="utf-8"))
    bundled = config["functions"]["api/index.py"]["includeFiles"]
    assert "backend/preview_dataset.json" in bundled
    assert "backend/preview_dataset_1.0.0.json" in bundled
    assert "frontend/*.html" in bundled


def test_production_provider_path_is_not_disabled_by_preview_guard():
    with patch.dict(os.environ, {"VERCEL_ENV": "production", "API_FOOTBALL_KEY": "simulated-key"}):
        assert not preview_mode.is_vercel_preview()
        assert api_football._headers()["x-apisports-key"] == "simulated-key"


def test_missing_or_invalid_frozen_data_fails_closed_without_manual_fallback():
    with _preview_env(), patch.object(preview_mode, "DATASET_PATH", Path("/never/exists/preview_dataset.json")):
        try:
            main.obtener_partidos_api()
        except HTTPException as error:
            assert error.status_code == 503
        else:
            raise AssertionError("Dataset ausente no debe caer al archivo real/manual")


def test_preview_html_route_injects_banner_without_external_dependencies():
    with _preview_env(), patch.object(main, "_contenido_admin", return_value="<html><head></head><body></body></html>"):
        response = main.pagina_admin()
    assert response.status_code == 200
    assert "PREVIEW · DATOS CONGELADOS · NO EN VIVO" in response.body.decode("utf-8")


def test_preview_scenario_filtering_does_not_mutate_dataset():
    with _preview_env():
        filtered = main.obtener_partidos_hoy("Club Demo Azul", "Atlético Muestra")
    assert len(filtered["partidos"]) == 1
    assert filtered["total_filtrado"] == 1
    assert len(preview_mode.preview_payload("partidos_hoy")["partidos"]) == 3


def ejecutar():
    pruebas = [
        test_preview_provider_blocks_before_key_quota_or_network_even_with_override,
        test_preview_quota_guard_never_reserves_or_touches_blob_even_with_override,
        test_preview_storage_rejects_reads_writes_clients_and_env_before_any_io,
        test_public_routes_serve_only_frozen_data_and_admin_demo_needs_no_real_token,
        test_every_cron_is_blocked_before_authentication_or_dependencies,
        test_frozen_dataset_is_detached_immutable_and_supports_empty_and_error_states,
        test_dataset_covers_scheduled_live_final_markets_and_separated_history,
        test_admin_html_and_home_are_branded_and_navigation_is_relative,
        test_production_provider_path_is_not_disabled_by_preview_guard,
        test_missing_or_invalid_frozen_data_fails_closed_without_manual_fallback,
        test_preview_html_route_injects_banner_without_external_dependencies,
        test_preview_scenario_filtering_does_not_mutate_dataset,
    ]
    aprobadas = 0
    for prueba in pruebas:
        prueba()
        aprobadas += 1
        print("✅ PASÓ - {}".format(prueba.__name__))
    print("Preview seguro: {}/{} pruebas pasaron".format(aprobadas, len(pruebas)))


if __name__ == "__main__":
    ejecutar()
