"""Shared validation domain for public match analysis inputs."""

from __future__ import annotations

import math
from typing import Dict


# Empirical outer fences are documented in docs/limites_entradas.md.
# Inputs are per-team match averages; reference observations are official
# full-match totals, making these intentionally permissive upper envelopes.
MAX_PROMEDIO_POR_MERCADO: Dict[str, float] = {
    "corners": 27.0,
    "goles": 9.0,
    "tarjetas": 16.0,
    "tiros": 23.0,
}
CUOTA_MINIMA = 1.01


def validar_promedio(valor: object, mercado: str, equipo: str) -> float:
    maximo = MAX_PROMEDIO_POR_MERCADO[mercado]
    try:
        numero = float(valor)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("El promedio de {} debe ser un número válido.".format(equipo)) from error
    if not math.isfinite(numero):
        raise ValueError("El promedio de {} debe ser un número finito.".format(equipo))
    if numero < 0:
        raise ValueError("El promedio de {} no puede ser negativo.".format(equipo))
    if numero > maximo:
        raise ValueError(
            "El promedio de {} para {} supera el máximo admitido de {} por partido.".format(
                equipo, mercado, maximo,
            )
        )
    return numero


def validar_cuota(valor: object) -> float:
    try:
        numero = float(valor)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("La cuota decimal debe ser un número válido.") from error
    if not math.isfinite(numero):
        raise ValueError("La cuota decimal debe ser un número finito.")
    if numero < CUOTA_MINIMA:
        raise ValueError("La cuota decimal mínima admitida es 1.01.")
    return numero


def normalizar_nombre_equipo(valor: object, etiqueta: str) -> str:
    if not isinstance(valor, str):
        raise ValueError("El nombre del equipo {} debe ser texto.".format(etiqueta))
    nombre = " ".join(valor.split())
    if not nombre:
        raise ValueError("Escribe el nombre del equipo {}.".format(etiqueta))
    return nombre


def clave_nombre_equipo(nombre: str) -> str:
    return " ".join(nombre.split()).casefold()


def validar_equipos_distintos(local: str, visitante: str) -> None:
    if clave_nombre_equipo(local) == clave_nombre_equipo(visitante):
        raise ValueError("El equipo local y el visitante deben ser diferentes.")
