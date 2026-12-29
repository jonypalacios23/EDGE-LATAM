# Líneas y comparación de cuotas

## Líneas actuales

Los analizadores manuales y la selección de Lista de Hoy tienen configuraciones distintas de córners:

| Flujo | Identificador | Línea |
|---|---|---:|
| Analizador manual de Córners | `analizar-corners` | Over 9.5 |
| Partido Completo, Córners | `analizar-corners` | Over 9.5 |
| Lista de Hoy / motor de selección | `corners_over_8_5` | Over 8.5 |

Goles usa Over 2.5, tarjetas Over 4.5 y tiros a puerta Over 8.5 en ambos flujos. El código confirma que son líneas configuradas en componentes distintos; no demuestra por sí mismo por qué se eligieron. Se mantienen separadas. Cada resultado y pick debe mostrar su propia línea. Esta intervención no cambia las líneas ni el cálculo.

## Cuota manual frente a precio pareado

El formulario manual recibe una cuota decimal de un solo lado. Calcula la probabilidad implícita bruta como `1 / cuota` y deriva el edge comparando la probabilidad estimada con ese valor. Sin la cuota opuesta, no se puede estimar el margen completo ni normalizar las probabilidades del mercado.

Además, los módulos manuales devuelven un campo `valor` basado en la fórmula existente de retorno esperado bruto `(probabilidad × cuota - 1) × 100`. Su recomendación compara ese valor con el umbral configurado por módulo. El Edge mostrado en puntos porcentuales (`probabilidad - 1/cuota`) es una magnitud distinta y no es el umbral de dicha recomendación. La interfaz ahora expone ambos valores con nombres separados; no altera sus fórmulas ni decisiones.

El código actual usa `valor >= 8` para Córners y `valor > 8` para Goles, Tarjetas y Tiros a Puerta. El flujo de Lista usa `EDGE_MINIMO = 0.08` sobre una comparación sin margen disponible y no clasifica como valor una comparación estimada. Estos criterios son distintos; se documentan sin armonizarlos.

Lista de Hoy usa la probabilidad sin margen cuando hay cuotas pareadas de ambos lados; si faltan, marca la comparación como estimada. Por eso el edge manual bruto no es metodológicamente equivalente al edge de Lista de Hoy.

Los análisis manuales solo calculan una respuesta en memoria. No crean snapshots, no se persisten en el histórico y no son evidencia prospectiva. En Preview se identifican expresamente como simulaciones con datos sintéticos.

## Terminología aprobada para analizadores manuales

La interfaz de Partido Completo y de los cuatro analizadores individuales presenta `SEÑAL FAVORABLE` o `SEÑAL NO FAVORABLE`. Estas etiquetas describen la clasificación estadística existente; no son instrucciones de apuesta ni certifican una oportunidad validada. Las fórmulas, umbrales, probabilidades, Edge y criterios internos de clasificación permanecen sin cambios.

Los resultados manuales siguen siendo simulaciones en memoria basadas en una sola cuota y su probabilidad implícita bruta (`1/cuota`). No equivalen a la comparación de mercado con cuotas pareadas de Lista de Hoy ni a evidencia prospectiva registrada. La etiqueta de presentación no modifica esa distinción ni los identificadores o contratos internos.
