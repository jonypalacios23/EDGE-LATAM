# Dominio de validación de promedios y cuotas

Los límites de entrada son una barrera de plausibilidad y protección del cálculo. No son límites de lo que puede ocurrir en un partido, no ajustan las distribuciones y no recortan probabilidades. Cero es válido; ausencia, valor negativo, dato no finito o un valor por encima del dominio se rechazan.

## Criterio reproducible

Se revisó la copia local de `backend/historico_partidos.json` al preparar esta intervención, sin modificarla. De 374 partidos archivados, se usaron únicamente totales finales marcados como resultado no estimado y con fuente API-Football. Para cada mercado, el tope se fijó en la cerca exterior superior `Q3 + 3 × IQR`, usando rango intercuartil (IQR) y rango más próximo (`ceil(p × n)`).

| Mercado | Observaciones oficiales | Q1 | Q3 | Cerca exterior calculada | Tope de entrada |
|---|---:|---:|---:|---:|---:|
| Córners | 108 | 7 | 12 | 27 | 27 por equipo/partido |
| Goles | 226 | 1 | 3 | 9 | 9 por equipo/partido |
| Tarjetas | 108 | 4 | 7 | 16 | 16 por equipo/partido |
| Tiros a puerta | 108 | 7 | 11 | 23 | 23 por equipo/partido |

Los datos de referencia son totales del partido, mientras que el formulario pide promedios por equipo. Usar la cerca del total del partido como techo individual es una envolvente conservadora y amplia para detectar errores de escala como `1000`; no pretende cubrir todos los eventos concebibles. Si futuras observaciones válidas exceden esos topes, se debe revisar y documentar el dominio con datos antes de cambiarlo.

## Cuota

Se acepta cuota decimal finita `>= 1.01`, igual que el mínimo visible de los formularios. Se rechazan cuotas menores, ausentes y no finitas.

Las constantes compartidas están en `backend/validacion_entradas.py`; los formularios reflejan los mismos topes y el backend vuelve a validarlos en cada solicitud.
