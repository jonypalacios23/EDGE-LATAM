from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import api_quota
import historico_storage
from operation_errors import OperationalError


def test_reserva_por_proceso_y_alertas_60_80_90_suspende_siguiente():
    api_quota.reset_memory_state_for_tests()
    with patch.dict(os.environ, {
        "API_FOOTBALL_DAILY_LIMIT": "10",
        "API_FOOTBALL_MINUTE_LIMIT": "100",
        "API_FOOTBALL_SUSPEND_PERCENT": "90",
        "API_FOOTBALL_ALERT_PERCENTAGES": "60,80,90",
    }), patch.object(api_quota, "_print_alerts") as alerts:
        for _ in range(6):
            api_quota.reserve_api_request("capture")
        for _ in range(2):
            api_quota.reserve_api_request("update")
        api_quota.reserve_api_request("evaluate")
        try:
            api_quota.reserve_api_request("capture")
        except OperationalError as error:
            assert error.code == "API_QUOTA_SUSPENDED"
            assert error.retryable is False
        else:
            raise AssertionError("Debe suspender al llegar al 90% diario")
    state = api_quota._MEMORY_STATE
    assert state["daily_reserved"] == 9
    assert state["process_counts"] == {"capture": 6, "update": 2, "evaluate": 1}
    emitted = [
        item["threshold_percent"]
        for call in alerts.call_args_list
        for item in call.args[0]
    ]
    assert {60, 80, 90}.issubset(set(emitted))


def test_cabeceras_del_proveedor_ajustan_limite_y_429_activa_cooldown():
    api_quota.reset_memory_state_for_tests()
    headers = {
        "X-RateLimit-Requests-Limit": "100",
        "X-RateLimit-Requests-Remaining": "10",
        "X-RateLimit-Limit": "50",
        "X-RateLimit-Remaining": "0",
    }
    with patch.dict(os.environ, {
        "API_FOOTBALL_DAILY_LIMIT": "7500",
        "API_FOOTBALL_MINUTE_LIMIT": "300",
        "API_FOOTBALL_SUSPEND_PERCENT": "90",
    }), patch.object(api_quota, "_print_alerts"):
        api_quota.reserve_api_request("capture")
        api_quota.record_response_headers(headers, 429, "capture")
        try:
            api_quota.reserve_api_request("update")
        except OperationalError as error:
            assert error.code == "API_QUOTA_SUSPENDED"
        else:
            raise AssertionError("429 y remaining=0 deben suspender la cuota coordinada")
    assert api_quota._MEMORY_STATE["provider_daily_limit"] == 100
    assert api_quota._MEMORY_STATE["provider_minute_remaining"] == 0
    assert api_quota._MEMORY_STATE["block_reason"] == "minute_429"


def test_conflicto_etag_relee_estado_compartido_y_preserva_reservas():
    class _FakeBlob:
        BlobNotFoundError = FileNotFoundError

        def __init__(self):
            self.reads = 0

        def get_blob(self, path, access="private"):
            self.reads += 1
            if self.reads == 1:
                payload, etag = {"date_utc": api_quota._utc_now().date().isoformat(), "daily_reserved": 0,
                                 "minute_epoch": int(api_quota._utc_now().timestamp()) // 60,
                                 "minute_reserved": 0, "process_counts": {}, "alerts_sent": []}, "etag-1"
            else:
                payload, etag = {"date_utc": api_quota._utc_now().date().isoformat(), "daily_reserved": 1,
                                 "minute_epoch": int(api_quota._utc_now().timestamp()) // 60,
                                 "minute_reserved": 1, "process_counts": {"update": 1}, "alerts_sent": []}, "etag-2"
            return SimpleNamespace(body=json.dumps(payload).encode(), metadata=SimpleNamespace(etag=etag))

    fake = _FakeBlob()
    write_etags = []
    write_payloads = []

    def _write(pathname, body, etag):
        write_etags.append(etag)
        write_payloads.append(json.loads(body.decode()))
        return len(write_etags) > 1

    with patch.object(api_quota, "_blob_parts", return_value=(object(), fake)), \
         patch.object(historico_storage, "write_blob_conditionally", side_effect=_write), \
         patch.object(api_quota, "_print_alerts"), \
         patch.dict(os.environ, {"API_FOOTBALL_DAILY_LIMIT": "7500", "API_FOOTBALL_MINUTE_LIMIT": "300"}):
        api_quota.reserve_api_request("capture")
    assert write_etags == ["etag-1", "etag-2"]
    # The retry read the concurrent reservation before the second conditional
    # write. No Python put_blob(if_match=...) call is involved.
    final = write_payloads[-1]
    assert final["daily_reserved"] == 2
    assert final["minute_reserved"] == 2
    assert final["process_counts"] == {"capture": 1, "update": 1}
    assert "if_match" not in final


def test_produccion_sin_blob_compartido_falla_cerrada():
    api_quota.reset_memory_state_for_tests()
    with patch.object(api_quota, "_blob_parts", side_effect=lambda: (_raise_missing_blob())), \
         patch.dict(os.environ, {"VERCEL": "1"}):
        try:
            api_quota.reserve_api_request("capture")
        except OperationalError as error:
            assert error.code == "API_QUOTA_COORDINATION_UNAVAILABLE"
        else:
            raise AssertionError("Vercel no debe usar un contador local aislado")


def test_vercel_preview_bloquea_consultas_si_no_se_habilita():
    with patch.dict(os.environ, {"VERCEL_ENV": "preview"}, clear=False):
        os.environ.pop("API_AUTOMATIONS_PREVIEW_ENABLED", None)
        try:
            api_quota.reserve_api_request("public_board")
        except OperationalError as error:
            assert error.code == "API_QUOTA_PREVIEW_DISABLED"
        else:
            raise AssertionError("Preview debe bloquear API-Football por defecto")


def _raise_missing_blob():
    raise OperationalError(
        "api_quota", "API_QUOTA_COORDINATION_UNAVAILABLE",
        "missing shared state", retryable=False,
    )


def ejecutar():
    pruebas = [
        test_reserva_por_proceso_y_alertas_60_80_90_suspende_siguiente,
        test_cabeceras_del_proveedor_ajustan_limite_y_429_activa_cooldown,
        test_conflicto_etag_relee_estado_compartido_y_preserva_reservas,
        test_produccion_sin_blob_compartido_falla_cerrada,
        test_vercel_preview_bloquea_consultas_si_no_se_habilita,
    ]
    aprobadas = 0
    for prueba in pruebas:
        prueba()
        aprobadas += 1
        print("✅ PASÓ - {}".format(prueba.__name__))
    print("Cuota API-Football: {}/{} pruebas pasaron".format(aprobadas, len(pruebas)))


if __name__ == "__main__":
    ejecutar()
