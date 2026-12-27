"""Isolated regression tests for analysis request validation and stale-result UI."""
from __future__ import annotations

import math
import asyncio
import json
import unittest
from pathlib import Path

from pydantic import ValidationError

import main


ROOT = Path(__file__).resolve().parents[1]


def asgi_post(path: str, payload: dict):
    """Send one isolated JSON request through the real FastAPI ASGI app."""
    incoming = json.dumps(payload, allow_nan=True).encode("utf-8")
    sent = []
    received = False

    async def receive():
        nonlocal received
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {"type": "http.request", "body": incoming, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode("ascii"), "query_string": b"",
        "headers": [(b"host", b"offline-test")], "server": ("offline-test", 80),
        "client": ("127.0.0.1", 4321), "root_path": "",
    }
    asyncio.run(main.app(scope, receive, send))
    status = sent[0]["status"]
    body = b"".join(item.get("body", b"") for item in sent if item["type"] == "http.response.body")
    return status, json.loads(body)


class AnalysisValidationTests(unittest.TestCase):
    def full_payload(self):
        return {
            "local": " CLUB   DEMO AZUL ",
            "visitante": "ATLETICO MUESTRA",
            "promedio_local": 5.8,
            "promedio_visitante": 4.7,
            "cuota_over_9_5": 1.90,
            "promedio_local_goles": 1.8,
            "promedio_visitante_goles": 1.4,
            "cuota_over_2_5": 1.40,
            "promedio_local_tarjetas": 2.8,
            "promedio_visitante_tarjetas": 2.4,
            "cuota_over_4_5": 1.40,
            "promedio_local_tiros": 5.2,
            "promedio_visitante_tiros": 4.1,
            "cuota_over_8_5": 1.40,
        }

    def test_full_reference_case_is_reproducible_and_keeps_market_values(self):
        req = main.AnalisisPartidoCompletoRequest(**self.full_payload())
        self.assertEqual(req.local, "CLUB DEMO AZUL")
        first = main.analizar_partido_completo_endpoint(req)
        second = main.analizar_partido_completo_endpoint(req)
        self.assertEqual(first, second)
        expected = [(60.3, 52.6, 7.7), (62.0, 71.4, -9.4), (59.4, 71.4, -12.0), (58.3, 71.4, -13.1)]
        self.assertEqual(len(first["mercados"]), 4)
        expected_lines = [
            "Más de 9.5 córners", "Más de 2.5 goles",
            "Más de 4.5 tarjetas", "Más de 8.5 tiros a puerta",
        ]
        for item, option, (prob, implied, edge) in zip(first["mercados"], expected_lines, expected):
            self.assertEqual(item["opcion"], option)
            self.assertAlmostEqual(item["probabilidad"] * 100, prob, delta=0.06)
            self.assertAlmostEqual(100 / item["cuota"], implied, delta=0.06)
            actual_edge = (item["probabilidad"] - 1 / item["cuota"]) * 100
            self.assertAlmostEqual(actual_edge, edge, delta=0.06)

    def test_names_trim_whitespace_and_reject_blank_or_duplicate(self):
        req = main.AnalisisPartidoCompletoRequest(**self.full_payload())
        self.assertEqual(req.local, "CLUB DEMO AZUL")
        for value in ("", "   \t  "):
            payload = self.full_payload()
            payload["local"] = value
            with self.assertRaises(ValidationError):
                main.AnalisisPartidoCompletoRequest(**payload)
        payload = self.full_payload()
        payload["visitante"] = " club   demo azul "
        with self.assertRaises(ValidationError):
            main.AnalisisPartidoCompletoRequest(**payload)
        payload["visitante"] = "Club Démo Azul"
        self.assertNotEqual(
            main.AnalisisPartidoCompletoRequest(**payload).local,
            main.AnalisisPartidoCompletoRequest(**payload).visitante,
        )

    def test_missing_fields_and_incorrect_types_are_rejected(self):
        payload = self.full_payload()
        del payload["cuota_over_9_5"]
        with self.assertRaises(ValidationError):
            main.AnalisisPartidoCompletoRequest(**payload)
        payload = self.full_payload()
        payload["promedio_local"] = "5.8"
        with self.assertRaises(ValidationError):
            main.AnalisisPartidoCompletoRequest(**payload)
        payload = self.full_payload()
        payload["promedio_local"] = True
        with self.assertRaises(ValidationError):
            main.AnalisisPartidoCompletoRequest(**payload)

    def test_zero_valid_and_negative_nonfinite_or_out_of_domain_rejected(self):
        base = self.full_payload()
        for market, field, maximum in (
            ("corners", "promedio_local", 27),
            ("goles", "promedio_local_goles", 9),
            ("tarjetas", "promedio_local_tarjetas", 16),
            ("tiros", "promedio_local_tiros", 23),
        ):
            payload = dict(base)
            payload[field] = 0.0
            req = main.AnalisisPartidoCompletoRequest(**payload)
            self.assertEqual(getattr(req, field), 0.0)
            for bad in (-0.01, math.inf, -math.inf, math.nan, maximum + 0.01):
                invalid = dict(base)
                invalid[field] = bad
                with self.subTest(market=market, bad=bad):
                    with self.assertRaises(ValidationError):
                        main.AnalisisPartidoCompletoRequest(**invalid)

    def test_quota_minimum_and_invalid_values(self):
        base = self.full_payload()
        for field in ("cuota_over_9_5", "cuota_over_2_5", "cuota_over_4_5", "cuota_over_8_5"):
            accepted = dict(base)
            accepted[field] = 1.01
            main.AnalisisPartidoCompletoRequest(**accepted)
            for bad in (1.0, 0.0, -1.0, math.inf, math.nan):
                invalid = dict(base)
                invalid[field] = bad
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValidationError):
                        main.AnalisisPartidoCompletoRequest(**invalid)

    def test_individual_endpoints_enforce_market_ranges_and_keep_zero(self):
        cases = (
            (main.AnalisisCornersRequest, "promedio_local", 27.1),
            (main.AnalisisGolesRequest, "promedio_local_goles", 9.1),
            (main.AnalisisTarjetasRequest, "promedio_local_tarjetas", 16.1),
            (main.AnalisisTirosRequest, "promedio_local_tiros", 23.1),
        )
        for model, field, bad in cases:
            payload = {name: 0.0 for name in model.model_fields if name.startswith("promedio_")}
            quota_field = next(name for name in model.model_fields if name.startswith("cuota_"))
            payload[quota_field] = 1.01
            main_model = model(**payload)
            self.assertIsNotNone(main_model)
            payload[field] = bad
            with self.subTest(model=model.__name__):
                with self.assertRaises(ValidationError):
                    model(**payload)

    def test_formula_outputs_are_independent_and_not_mutated(self):
        req = main.AnalisisPartidoCompletoRequest(**self.full_payload())
        response = main.analizar_partido_completo_endpoint(req)
        self.assertEqual([item["mercado"] for item in response["mercados"]], ["Córners", "Goles", "Tarjetas", "Tiros a Puerta"])
        changed = self.full_payload()
        changed["promedio_local_goles"] = 0.0
        changed["promedio_visitante_goles"] = 0.0
        changed_response = main.analizar_partido_completo_endpoint(main.AnalisisPartidoCompletoRequest(**changed))
        self.assertEqual(response["mercados"][0], changed_response["mercados"][0])
        self.assertNotEqual(response["mercados"][1], changed_response["mercados"][1])

    def test_frontend_marks_results_stale_and_displays_line_for_all_classes(self):
        source = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aviso-desactualizado", source)
        self.assertIn("Resultado desactualizado", source)
        self.assertIn("${analisis.opcion}", source)
        self.assertIn("/analizar-partido-completo", source)

    def test_http_endpoints_reject_invalid_data_and_accept_zero_without_external_io(self):
        payload = self.full_payload()
        payload["local"] = "  "
        status, body = asgi_post("/analizar-partido-completo", payload)
        self.assertEqual(status, 422)
        self.assertIn("equipo local", str(body).lower())

        payload = self.full_payload()
        payload["visitante"] = " club   demo azul "
        status, body = asgi_post("/analizar-partido-completo", payload)
        self.assertEqual(status, 422)
        self.assertIn("deben ser diferentes", str(body).lower())

        payload = self.full_payload()
        payload["promedio_local"] = 1000.0
        status, body = asgi_post("/analizar-partido-completo", payload)
        self.assertEqual(status, 422)
        self.assertNotIn("Traceback", str(body))

        payload = self.full_payload()
        payload["promedio_local"] = 0.0
        status, body = asgi_post("/analizar-partido-completo", payload)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["mercados"]), 4)

    def test_combined_endpoint_is_memory_only_and_does_not_touch_provider_or_history(self):
        from unittest.mock import patch
        import api_quota

        fail = AssertionError("El análisis manual intentó tocar un proveedor o el histórico")
        with patch.object(api_quota, "reserve_api_request", side_effect=fail), \
             patch.object(main, "buscar_resultado_por_ids", side_effect=fail), \
             patch.object(main, "obtener_cuotas_fixture", side_effect=fail), \
             patch.object(main, "read_history", side_effect=fail), \
             patch.object(main, "write_history", side_effect=fail), \
             patch.object(main, "_blob_configured", side_effect=fail):
            status, body = asgi_post("/analizar-partido-completo", self.full_payload())
        self.assertEqual(status, 200)
        self.assertEqual(len(body["mercados"]), 4)

        incomplete = self.full_payload()
        del incomplete["cuota_over_8_5"]
        status, _ = asgi_post("/analizar-partido-completo", incomplete)
        self.assertEqual(status, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
