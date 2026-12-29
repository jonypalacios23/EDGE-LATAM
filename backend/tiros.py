from __future__ import annotations

from math import exp, factorial
from typing import Dict, Union

if __package__:
    from .value import calcular_valor
    from .validacion_entradas import validar_cuota, validar_promedio
else:
    from value import calcular_valor
    from validacion_entradas import validar_cuota, validar_promedio


def analizar_tiros(
    promedio_local_tiros: float,
    promedio_visitante_tiros: float,
    cuota_over_8_5: float,
) -> Dict[str, Union[float, str]]:
    """Estima la probabilidad de 9 o más tiros a puerta con Poisson."""
    promedio_local_tiros = validar_promedio(promedio_local_tiros, "tiros", "local")
    promedio_visitante_tiros = validar_promedio(promedio_visitante_tiros, "tiros", "visitante")
    cuota_over_8_5 = validar_cuota(cuota_over_8_5)

    media_total = promedio_local_tiros + promedio_visitante_tiros
    probabilidad = 1 - sum(
        exp(-media_total) * media_total**k / factorial(k)
        for k in range(9)
    )
    valor = calcular_valor(probabilidad, cuota_over_8_5)

    return {
        "probabilidad": round(probabilidad, 4),
        "cuota": cuota_over_8_5,
        "valor": round(valor, 2),
        "recomendacion": "OVER 8.5" if valor > 8 else "NO HAY VALOR",
    }
