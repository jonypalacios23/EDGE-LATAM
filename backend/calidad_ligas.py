from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from typing import Dict, List, Optional


MERCADOS_REQUERIDOS = (
    "corners_over_8_5",
    "goles_over_2_5",
    "tarjetas_over_4_5",
    "tiros_over_8_5",
    "doble_oportunidad_1x",
)
MIN_PARTIDOS_FINALES = 10
COBERTURA_MINIMA = 0.80
VENTANA_PARTIDOS = 30
ROOT = Path(__file__).resolve().parent


def clave_liga(partido: Dict[str, object]) -> str:
    league_id = partido.get("league_id")
    if league_id is not None:
        return "id:{}".format(league_id)
    return _alias_liga(partido)


def _alias_liga(partido: Dict[str, object]) -> str:
    return "nombre:{}:{}".format(
        str(partido.get("pais") or "").strip().casefold(),
        str(partido.get("liga") or partido.get("liga_api") or "").strip().casefold(),
    )


def _minimos_configurados() -> Dict[str, int]:
    try:
        config = json.loads((ROOT / "ligas_habilitadas.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    salida = {}
    for item in config.get("ligas_habilitadas", []):
        if not isinstance(item, dict):
            continue
        try:
            minimo = int(item.get("min_partidos_cobertura", MIN_PARTIDOS_FINALES))
        except (TypeError, ValueError):
            minimo = MIN_PARTIDOS_FINALES
        salida[_alias_liga({"pais": item.get("pais"), "liga": item.get("liga_app")})] = max(1, minimo)
    return salida


def resumir_cobertura_ligas(partidos: object) -> Dict[str, Dict[str, object]]:
    """Measure observed final-stat coverage from the configured provider, by market."""
    filas = partidos if isinstance(partidos, list) else []
    grupos: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for partido in filas:
        if isinstance(partido, dict) and partido.get("es_finalizado"):
            grupos[clave_liga(partido)].append(partido)
            alias = _alias_liga(partido)
            if alias != clave_liga(partido):
                grupos[alias].append(partido)

    salida: Dict[str, Dict[str, object]] = {}
    minimos_configurados = _minimos_configurados()
    for clave, juegos in grupos.items():
        juegos.sort(key=lambda item: str(item.get("fecha_local") or item.get("fecha") or ""), reverse=True)
        muestra = juegos[:VENTANA_PARTIDOS]
        liquidados = {mercado: 0 for mercado in MERCADOS_REQUERIDOS}
        for juego in muestra:
            picks = juego.get("picks_valor", [])
            por_tipo = {
                str(pick.get("tipo")): pick
                for pick in picks if isinstance(pick, dict)
            } if isinstance(picks, list) else {}
            for mercado in MERCADOS_REQUERIDOS:
                pick = por_tipo.get(mercado)
                if (
                    isinstance(pick, dict)
                    and pick.get("resultado_estimado") is False
                    and pick.get("resultado_fuente") in {"API-Football", "API Football"}
                    and pick.get("resultado_pick") in {"GANADO", "PERDIDO"}
                ):
                    liquidados[mercado] += 1

        cantidad = len(muestra)
        minimo_requerido = minimos_configurados.get(clave, MIN_PARTIDOS_FINALES)
        cobertura = {
            mercado: (liquidados[mercado] / cantidad if cantidad else 0.0)
            for mercado in MERCADOS_REQUERIDOS
        }
        elegible = (
            cantidad >= minimo_requerido
            and all(liquidados[mercado] >= minimo_requerido for mercado in MERCADOS_REQUERIDOS)
            and all(cobertura[mercado] >= COBERTURA_MINIMA for mercado in MERCADOS_REQUERIDOS)
        )
        salida[clave] = {
            "elegible": elegible,
            "partidos_finalizados_observados": cantidad,
            "minimo_requerido": minimo_requerido,
            "cobertura_minima_requerida": COBERTURA_MINIMA,
            "liquidados_oficiales_por_mercado": liquidados,
            "cobertura_por_mercado": cobertura,
            "criterio": "Cobertura observada en el histórico EDGE-LATAM; estadísticas finales confirmadas por API-Football.",
        }
    return salida


def liga_elegible(partido: Dict[str, object], cobertura: Dict[str, Dict[str, object]]) -> bool:
    calidad: Optional[Dict[str, object]] = cobertura.get(clave_liga(partido))
    if not calidad or not calidad.get("elegible"):
        calidad = cobertura.get(_alias_liga(partido))
    return bool(calidad and calidad.get("elegible"))
