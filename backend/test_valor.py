from __future__ import annotations

from datetime import date

from valor import (
    calcular_picks_valor_partido,
    liquidar_picks_finalizados,
    probabilidad_poisson_over,
    seleccionar_picks_dia,
)
from modelos_probabilidad import media_cuenta_jerarquica_equipos, observaciones_cuenta_equipo
from calibracion import metricas_calibracion


def partido_con_valor():
    return {
        "local": "Local",
        "visitante": "Visitante",
        "analisis_10anos_local": {
            "total_partidos_10anos": 100,
            "over25_pct": 68,
            "prom_goles_casa_10anos": 1.8,
        },
        "analisis_10anos_vis": {
            "total_partidos_10anos": 100,
            "over25_pct": 68,
            "prom_goles_fuera_10anos": 1.0,
        },
        "corners": {"promedio_total_10anos": 10.0, "confianza": "Media"},
        "goles": {"promedio_total_10anos": 2.8, "confianza": "Alta"},
        "tarjetas": {"promedio_total_10anos": 5.5, "confianza": "Media"},
        "tiros_a_puerta": {"promedio_total_10anos": 10.0, "confianza": "Media"},
        "odds": {
            "corners_over_8_5": 1.92,
            "goles_over_2_5": 1.92,
            "tarjetas_over_4_5": 1.92,
            "tiros_over_8_5": 1.92,
            "doble_oportunidad_1x": 1.92,
        },
    }


def test_reference_odds_never_claim_value():
    assert 0 < probabilidad_poisson_over(10.0, 8.5) < 1
    picks = calcular_picks_valor_partido(partido_con_valor())
    assert len(picks) == 5
    assert all(not pick["tiene_valor"] for pick in picks)
    assert all(pick["comparacion_estimada"] and pick["stake_pct"] == 0 for pick in picks)
    assert all(not pick["cuota_estimada"] for pick in picks)


def test_paired_real_odds_enable_fair_comparison():
    partido = partido_con_valor()
    partido["odds"] = {
        "goles_over_2_5": {
            "over": 2.20, "under": 1.65, "probabilidad_sin_margen": (1 / 2.20) / (1 / 2.20 + 1 / 1.65), "source": "Casa de prueba",
        }
    }
    picks = calcular_picks_valor_partido(partido)
    goles = next(pick for pick in picks if pick["tipo"] == "goles_over_2_5")
    assert not goles["comparacion_estimada"]
    assert goles["probabilidad_implicita"] == partido["odds"]["goles_over_2_5"]["probabilidad_sin_margen"]
    assert goles["cuota_fuente"] == "Casa de prueba"
    assert all(pick["comparacion_estimada"] for pick in picks if pick is not goles)


def test_estimated_odds_are_marked():
    partido = partido_con_valor()
    del partido["odds"]
    picks = calcular_picks_valor_partido(partido)
    assert len(picks) == 5
    assert all(pick["cuota_estimada"] for pick in picks)


def test_every_market_is_returned_for_every_match():
    partidos = [partido_con_valor() for _ in range(4)]
    total = seleccionar_picks_dia(partidos)
    assert total == 0
    assert all(len(partido["picks_valor"]) == 5 for partido in partidos)
    for partido in partidos:
        assert all("tiene_valor" in pick for pick in partido["picks_valor"])


def test_finalized_pick_settlement_uses_market_data():
    partido = partido_con_valor()
    partido.update({
        "estado": "FINALIZADO",
        "es_finalizado": True,
        "goles_local": 2,
        "goles_visitante": 0,
        "picks_valor": [
            {"tipo": "goles_over_2_5", "linea": 2.5},
            {"tipo": "corners_over_8_5", "linea": 8.5},
            {"tipo": "doble_oportunidad_1x", "linea": None},
        ],
    })
    liquidar_picks_finalizados(partido, {
        "estado": "finalizado",
        "fuente": "API-Football",
        "marcador_local": 2,
        "marcador_visitante": 0,
        "corners_total": 11,
    })
    assert [pick["resultado_pick"] for pick in partido["picks_valor"]] == ["PERDIDO", "GANADO", "GANADO"]


def test_historico_completo_parcial_y_equipos_nuevos():
    completo = calcular_picks_valor_partido(partido_con_valor())
    assert all(pick["confianza"] == "Alta" and pick["badge_datos"] == "Datos: 10 años completos" for pick in completo)

    parcial = partido_con_valor()
    for equipo in ("analisis_10anos_local", "analisis_10anos_vis"):
        parcial[equipo]["total_partidos_10anos"] = 45
    picks_parciales = calcular_picks_valor_partido(parcial)
    assert all(pick["confianza"] == "Media" for pick in picks_parciales)
    assert all("45 partidos" in pick["badge_datos"] for pick in picks_parciales)

    nuevo = {
        "local": "Popayan", "visitante": "Rival con histórico", "local_id": 1448,
        "liga": "Primera B", "league_id": 240,
        "analisis_10anos_vis": {"total_partidos_10anos": 45, "prom_goles_fuera_10anos": 1.1, "over25_pct": 48},
    }
    picks_nuevo = calcular_picks_valor_partido(nuevo)
    assert len(picks_nuevo) == 5
    assert all(pick["confianza"] == "Baja" for pick in picks_nuevo)
    assert all("promedio liga Primera B" in pick["badge_datos"] for pick in picks_nuevo)
    assert all(pick["probabilidad_real"] is not None and pick["edge"] is not None for pick in picks_nuevo)
    assert all(pick["stake_pct"] <= 1 for pick in picks_nuevo)

    dos_nuevos = {"local": "Nuevo A", "visitante": "Nuevo B", "league_id": 240, "liga": "Primera B"}
    picks_dos_nuevos = calcular_picks_valor_partido(dos_nuevos)
    assert len(picks_dos_nuevos) == 5
    assert all(pick["confianza"] == "Baja" and "Primera B" in pick["badge_datos"] for pick in picks_dos_nuevos)
    assert all(pick["probabilidad_real"] is not None and pick["edge"] is not None for pick in picks_dos_nuevos)


def test_missing_official_stats_remain_pending():
    partido = partido_con_valor()
    partido.update({"league_id": 239, "estado": "FINALIZADO", "es_finalizado": True, "goles_local": 2, "goles_visitante": 0})
    partido["picks_valor"] = [
        {"tipo": "corners_over_8_5", "mercado": "+8.5 Córners", "linea": 8.5},
        {"tipo": "tarjetas_over_4_5", "mercado": "Over 4.5 Tarjetas", "linea": 4.5},
    ]
    liquidar_picks_finalizados(partido, {"estado": "finalizado", "fuente": "API-Football", "marcador_local": 2, "marcador_visitante": 0})
    picks = partido["picks_valor"]
    assert [pick["resultado_pick"] for pick in picks] == ["PENDIENTE", "PENDIENTE"]
    assert all(pick["resultado_nota"] == "Esperando estadística oficial API-Football" for pick in picks)


def test_partial_team_count_shrinks_toward_league():
    historia = [{
        "fecha": "2026-11-01", "fecha_local": "2026-11-01", "liga": "Primera A", "es_finalizado": True,
        "local": "Local", "visitante": "Otro", "local_id": 10, "visitante_id": 20,
        "picks_valor": [{
            "tipo": "corners_over_8_5", "resultado_pick": "GANADO", "total_real": 14,
            "resultado_fuente": "API-Football", "resultado_estimado": False,
        }],
    }]
    media, muestras, motivo = media_cuenta_jerarquica_equipos(
        9.2, historia, "corners_over_8_5", 10, "Local", 30, "Nuevo", date(2026, 11, 11), "Primera A",
    )
    assert muestras == 1 and 9.2 < media < 14, (media, muestras)
    assert "histórico de un equipo" in motivo


def test_modelo_separa_historico_por_liga_id():
    historia = []
    for liga_id, total in ((239, 13), (240, 2)):
        historia.append({
            "fecha": "2026-11-01", "fecha_local": "2026-11-01", "liga": "Liga Colombia",
            "league_id": liga_id, "es_finalizado": True,
            "local": "Local", "visitante": "Otro", "local_id": 10, "visitante_id": 20,
            "picks_valor": [{
                "tipo": "corners_over_8_5", "resultado_pick": "GANADO", "total_real": total,
                "resultado_fuente": "API-Football", "resultado_estimado": False,
            }],
        })
    muestra = observaciones_cuenta_equipo(
        historia, "corners_over_8_5", 10, "Local", date(2026, 11, 11), "Liga Colombia", 239,
    )
    assert len(muestra) == 1 and muestra[0][0] == 13.0 and 0 < muestra[0][1] <= 1, muestra


def test_calibracion_usa_solo_liquidaciones_oficiales():
    historia = [{
        "es_finalizado": True,
        "picks_valor": [
            {"tipo": "corners_over_8_5", "resultado_pick": "GANADO", "probabilidad_real": .7,
             "resultado_fuente": "API-Football", "resultado_estimado": False},
            {"tipo": "corners_over_8_5", "resultado_pick": "GANADO", "probabilidad_real": .7,
             "resultado_fuente": "Estimado", "resultado_estimado": True},
            {"tipo": "corners_over_8_5", "resultado_pick": "GANADO", "probabilidad_real": .7},
        ],
    }]
    assert metricas_calibracion(historia)["corners_over_8_5"] == 1


if __name__ == "__main__":
    pruebas = [
        test_reference_odds_never_claim_value,
        test_paired_real_odds_enable_fair_comparison,
        test_estimated_odds_are_marked,
        test_every_market_is_returned_for_every_match,
        test_finalized_pick_settlement_uses_market_data,
        test_historico_completo_parcial_y_equipos_nuevos,
        test_missing_official_stats_remain_pending,
        test_partial_team_count_shrinks_toward_league,
        test_modelo_separa_historico_por_liga_id,
        test_calibracion_usa_solo_liquidaciones_oficiales,
    ]
    for prueba in pruebas:
        prueba()
        print("✅ PASÓ - {}".format(prueba.__name__))
