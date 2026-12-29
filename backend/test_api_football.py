from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from api_football import (
    _sum_stat,
    _parse_odds,
    buscar_resultado_por_ids,
    obtener_resultados_partidos,
    _fixture_to_result,
)
from main import liquidar_mercado, obtener_partidos_hoy


def probar_suma_estadisticas_por_equipo():
    response = [
        {"statistics": [
            {"type": "Corner Kicks", "value": 2},
            {"type": "Yellow Cards", "value": 3},
            {"type": "Red Cards", "value": None},
        ]},
        {"statistics": [
            {"type": "Corner Kicks", "value": 4},
            {"type": "Yellow Cards", "value": 2},
            {"type": "Red Cards", "value": 1},
        ]},
    ]
    assert _sum_stat(response, "Corner Kicks") == 6
    assert _sum_stat(response, "Yellow Cards") == 5
    assert _sum_stat(response, "Red Cards") is None


def probar_no_hay_total_si_statistics_vacio():
    assert _sum_stat([], "Corner Kicks") is None
    assert _sum_stat([], "Yellow Cards") is None


def probar_liquidacion_usa_estadisticas_y_no_marcador():
    final = {
        "estado": "finalizado",
        "marcador_local": 2,
        "marcador_visitante": 1,
        "corners_total": 6,
        "tarjetas_total": 6,
    }
    corners = liquidar_mercado(final, {"tipo": "corners", "direccion": "mas", "linea": 9.5})
    cards = liquidar_mercado(final, {"tipo": "tarjetas", "direccion": "mas", "linea": 4.5})
    assert corners["estado"] == "PERDIDO", corners
    assert "API-Football" in corners["texto"]
    assert cards["estado"] == "GANADO", cards
    without_stats = liquidar_mercado(
        {"estado": "finalizado", "marcador_local": 20, "marcador_visitante": 0},
        {"tipo": "corners", "direccion": "mas", "linea": 9.5},
    )
    assert without_stats["estado"] == "PENDIENTE", without_stats
    assert without_stats["texto"] == "Esperando estadística oficial API-Football"


def probar_fixture_y_coincidencia():
    fixture = {
        "fixture": {"id": 12345, "date": "2026-11-08T23:10:00+00:00", "status": {"short": "FT", "elapsed": 90}},
        "teams": {
            "home": {"id": 1111, "name": "Deportes Tolima"},
            "away": {"id": 1120, "name": "Millonarios"},
        },
        "goals": {"home": 2, "away": 1},
        "league": {"name": "Liga BetPlay"},
    }
    with patch("api_football._stats_for_fixture", return_value={"corners_total": 6, "tarjetas_total": 6}):
        result = _fixture_to_result(fixture)
    assert result and result["estado"] == "finalizado", result
    assert result["fixture_id"] == 12345
    assert datetime.fromisoformat(result["consultado_en"]).utcoffset() == timedelta(0)
    assert buscar_resultado_por_ids(1111, 1120, [result]) == result
    assert buscar_resultado_por_ids(1111, 1460, [result]) is None


def probar_odds_reales_sin_vig_por_mercado():
    payload = {"response": [{"bookmakers": [{"name": "Casa de prueba", "bets": [
        {"name": "Goals Over/Under", "values": [
            {"value": "Over 2.5", "odd": "2.10", "handicap": "2.5"},
            {"value": "Under 2.5", "odd": "1.75", "handicap": "2.5"},
        ]},
        {"name": "Corners Over/Under", "values": [
            {"value": "Over 8.5", "odd": "1.95", "handicap": "8.5"},
            {"value": "Under 8.5", "odd": "1.85", "handicap": "8.5"},
        ]},
        {"name": "Match Winner", "values": [
            {"value": "Home", "odd": "2.0"}, {"value": "Draw", "odd": "3.2"}, {"value": "Away", "odd": "3.8"},
        ]},
        {"name": "Double Chance", "values": [
            {"value": "Home/Draw", "odd": "1.25"}, {"value": "Draw/Away", "odd": "1.75"},
        ]},
    ]}]}]}
    parsed = _parse_odds(payload)
    assert set(parsed) == {"goles_over_2_5", "corners_over_8_5", "doble_oportunidad_1x"}, parsed
    goles = parsed["goles_over_2_5"]
    assert goles["over"] == 2.10 and goles["under"] == 1.75
    assert abs(goles["probabilidad_sin_margen"] - ((1 / 2.10) / (1 / 2.10 + 1 / 1.75))) < 1e-9
    assert goles["periodo"] is None
    assert goles["reglas_liquidacion_verificadas"] is False
    assert goles["api_market_name"] == "Goals Over/Under"
    assert parsed["doble_oportunidad_1x"]["over"] == 1.25
    assert 0 < parsed["doble_oportunidad_1x"]["probabilidad_sin_margen"] < 1


def probar_endpoint_conecta_odds_y_marca_estimacion():
    from main import obtener_partidos_api

    partido = {
        "fixture_id": 444,
        "fecha": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
        "local": "Local", "visitante": "Visitante", "local_id": 10, "visitante_id": 20,
        "liga": "Primera A", "league_id": 239, "estado": "NS", "resultado_real": None,
        "analisis_10anos_local": {}, "analisis_10anos_vis": {},
    }
    cuotas = {
        "goles_over_2_5": {
            "over": 2.1, "under": 1.7, "probabilidad_sin_margen": (1 / 2.1) / (1 / 2.1 + 1 / 1.7), "source": "Book",
        }
    }
    with patch("main.obtener_cartelera_diaria", return_value=[partido]), \
         patch("main.read_history", return_value=({"partidos": []}, None)), \
         patch("main.obtener_resultados_partidos", return_value=[]), \
         patch("main.obtener_resultado_por_fixture_id", return_value=None), \
         patch("main.obtener_cuotas_fixture", return_value=cuotas) as consultar_cuotas, \
         patch("main.liga_elegible", return_value=True), \
         patch("main.partido_en_liga_habilitada", return_value=True), \
         patch("main._guardar_historico"):
        respuesta = obtener_partidos_api()
    consultar_cuotas.assert_called_once_with(444)
    picks = respuesta["partidos"][0]["picks_valor"]
    goles = next(pick for pick in picks if pick["tipo"] == "goles_over_2_5")
    corners = next(pick for pick in picks if pick["tipo"] == "corners_over_8_5")
    assert goles["comparacion_estimada"] and goles["cuota_fuente"] == "Book"
    assert goles["comparacion_economica"] == "NO_EVALUABLE"
    assert goles["valor_esperado_teorico"] is None and goles["stake_pct"] == 0
    assert corners["comparacion_estimada"] and not corners["tiene_valor"]


def probar_reutiliza_odds_guardadas_entre_instancias():
    from main import obtener_partidos_api

    partido = {
        "fixture_id": 445,
        "fecha": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        "local": "Local", "visitante": "Visitante", "local_id": 10, "visitante_id": 20,
        "liga": "Primera A", "league_id": 239, "estado": "NS", "resultado_real": None,
        "analisis_10anos_local": {}, "analisis_10anos_vis": {},
    }
    odds = {
        "_meta": {"capturada_en": datetime.now(timezone.utc).isoformat(), "api_ok": True},
        "goles_over_2_5": {
            "over": 2.1, "under": 1.7, "probabilidad_sin_margen": (1 / 2.1) / (1 / 2.1 + 1 / 1.7), "source": "Book",
        },
    }
    historico = {"partidos": [{"fixture_id": 445, "odds": odds}]}
    with patch("main.obtener_cartelera_diaria", return_value=[partido]), \
         patch("main.read_history", return_value=(historico, None)), \
         patch("main.obtener_resultados_partidos", return_value=[]), \
         patch("main.obtener_resultado_por_fixture_id", return_value=None), \
         patch("main.obtener_cuotas_fixture") as consultar_cuotas, \
         patch("main.liga_elegible", return_value=True), \
         patch("main.partido_en_liga_habilitada", return_value=True), \
         patch("main._guardar_historico"):
        respuesta = obtener_partidos_api()
    consultar_cuotas.assert_not_called()
    goles = next(pick for pick in respuesta["partidos"][0]["picks_valor"] if pick["tipo"] == "goles_over_2_5")
    assert goles["comparacion_estimada"]
    assert goles["comparacion_economica"] == "NO_EVALUABLE"


def probar_consulta_por_team_id_y_fecha_corta():
    fixture = {
        "fixture": {"id": 987, "date": "2026-11-10T20:30:00+00:00", "status": {"short": "NS"}},
        "teams": {
            "home": {"id": 1129, "name": "Envigado"},
            "away": {"id": 1460, "name": "Popayan"},
        },
        "goals": {"home": None, "away": None},
        "league": {"name": "Primera B"},
    }
    requests = []

    def fake_get_json(endpoint, params):
        requests.append((endpoint, params.copy()))
        return {"response": [fixture]}

    match = {
        "local": "Envigado",
        "visitante": "Boca Juniors de Cali",
        "local_id": 1129,
        "visitante_id": 1460,
        "fecha": "2026-11-10T20:30:00+00:00",
    }
    with patch("api_football._get_json", side_effect=fake_get_json):
        results = obtener_resultados_partidos([match])
    assert len(results) == 1, results
    assert {results[0]["local_id"], results[0]["visitante_id"]} == {1129, 1460}
    assert len(requests) == 2, requests
    assert all(endpoint == "fixtures" for endpoint, _ in requests)
    assert {params["team"] for _, params in requests} == {"1129", "1460"}
    assert all(params["date"] == "2026-11-10" for _, params in requests)


def probar_sin_coincidencia_conserva_prediccion_guardada():
    partidos_path = Path(__file__).with_name("partidos_hoy.json")
    stored = json.loads(partidos_path.read_text(encoding="utf-8"))
    boca = next(partido for partido in stored["partidos"] if partido.get("visitante_id") == 1460)
    expected_prediction = boca.get("prediccion")
    resultado_ajeno = {
        "local_id": 9991,
        "visitante_id": 9992,
        "local": "Otro local",
        "visitante": "Otro visitante",
    }
    with patch("main.obtener_resultados_partidos", return_value=[resultado_ajeno]), \
         patch("main.partido_en_liga_habilitada", return_value=True):
        response = obtener_partidos_hoy(local=boca["local"], visitante=boca["visitante"])
    response_boca = response["partidos"][0]
    assert response_boca["resultado_real"] is None
    assert response_boca["prediccion"] == expected_prediction
    assert response_boca["analisis_10anos_vis"] == boca["analisis_10anos_vis"]


def probar_api_key_desde_entorno_o_env_local():
    from api_football import API_KEY_ENV, _headers, _load_api_key

    with tempfile.TemporaryDirectory() as temp_dir:
        env_path = Path(temp_dir) / ".env"
        env_path.write_text("# local secret\nAPI_FOOTBALL_KEY='archivo-secreto'\n", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            assert _load_api_key(env_path) == "archivo-secreto"

        with patch.dict(os.environ, {API_KEY_ENV: "variable-secreta"}, clear=True):
            assert _load_api_key(env_path) == "variable-secreta"
            assert _headers()["x-apisports-key"] == "variable-secreta"

    with patch.dict(os.environ, {}, clear=True), patch(
        "api_football.Path.resolve", return_value=Path("/ruta/inexistente/backend/api_football.py")
    ):
        try:
            _headers()
        except Exception as error:
            assert getattr(error, "code", None) == "CONFIG_API_KEY_MISSING"
            return
    raise AssertionError("Debía fallar cuando no hay clave en entorno ni en .env")


def main():
    pruebas = [
        ("Suma córners y tarjetas de ambos equipos", probar_suma_estadisticas_por_equipo),
        ("Estadísticas vacías quedan sin total", probar_no_hay_total_si_statistics_vacio),
        ("Liquida por estadísticas; ignora el marcador", probar_liquidacion_usa_estadisticas_y_no_marcador),
        ("Reconoce el fixture y sus equipos", probar_fixture_y_coincidencia),
        ("Lee cuotas pareadas y quita el margen del mercado", probar_odds_reales_sin_vig_por_mercado),
        ("Conecta cuotas del backend y etiqueta mercados sin precio pareado", probar_endpoint_conecta_odds_y_marca_estimacion),
        ("Reutiliza cuotas persistidas después de un arranque frío", probar_reutiliza_odds_guardadas_entre_instancias),
        ("Consulta fixtures por ID y fecha YYYY-MM-DD", probar_consulta_por_team_id_y_fecha_corta),
        ("Sin coincidencia conserva pronóstico e histórico", probar_sin_coincidencia_conserva_prediccion_guardada),
        ("Lee la clave del entorno o del .env local", probar_api_key_desde_entorno_o_env_local),
    ]
    aprobadas = 0
    for nombre, prueba in pruebas:
        try:
            prueba()
            aprobadas += 1
            print("✅ PASÓ - {}".format(nombre))
        except Exception as error:
            print("❌ FALLÓ - {}: {}".format(nombre, error))
    print("API-Football: {}/{} pruebas pasaron".format(aprobadas, len(pruebas)))
    if aprobadas != len(pruebas):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
