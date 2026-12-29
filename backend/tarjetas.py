from __future__ import annotations

from math import exp, factorial
from typing import Dict, Union

if __package__:
    from .value import calcular_valor
    from .validacion_entradas import validar_cuota, validar_promedio
else:
    from value import calcular_valor
    from validacion_entradas import validar_cuota, validar_promedio


def analizar_tarjetas(
    promedio_local_tarjetas: float,
    promedio_visitante_tarjetas: float,
    cuota_over_4_5: float,
) -> Dict[str, Union[float, str]]:
    """Estima la probabilidad de 5 o más tarjetas con una distribución Poisson."""
    promedio_local_tarjetas = validar_promedio(promedio_local_tarjetas, "tarjetas", "local")
    promedio_visitante_tarjetas = validar_promedio(promedio_visitante_tarjetas, "tarjetas", "visitante")
    cuota_over_4_5 = validar_cuota(cuota_over_4_5)

    media_total = promedio_local_tarjetas + promedio_visitante_tarjetas
    probabilidad = 1 - sum(
        exp(-media_total) * media_total**k / factorial(k)
        for k in range(5)
    )
    valor = calcular_valor(probabilidad, cuota_over_4_5)

    return {
        "probabilidad": round(probabilidad, 4),
        "cuota": cuota_over_4_5,
        "valor": round(valor, 2),
        "recomendacion": "OVER 4.5" if valor > 8 else "NO HAY VALOR",
    }
