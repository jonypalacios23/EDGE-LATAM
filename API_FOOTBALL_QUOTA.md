# Control de cuota API-Football

## Presupuesto conocido y estimación

El plan PRO confirmado por el dueño permite 7.500 solicitudes diarias y 300 por minuto. El código conserva esos límites como valores iniciales, configurables mediante `API_FOOTBALL_DAILY_LIMIT` y `API_FOOTBALL_MINUTE_LIMIT`. Si las cabeceras del proveedor informan un límite menor, se usa el menor entre el límite configurado y el informado. Si el plan cambia, hay que ajustar las variables después de confirmar el nuevo contrato.

El ciclo sigue en 15 minutos: 96 ejecuciones nominales por día para cada job.

| Proceso | Solicitudes base por ejecución | Adicionales posibles |
|---|---:|---|
| Captura prepartido | 1 `fixtures?date=...` | Una consulta `odds?fixture=...` por cada partido que requiera primera captura o cierre; sin candidatos no consulta cuotas. |
| Actualización de resultados | 1 consulta de cartelera | Por partido en vivo/finalizado, hasta 1 consulta de estadísticas y 1 de eventos; por partido que requiera revalidación, 1 consulta de fixture por ID; un partido anterior manual puede requerir 2 consultas por team ID y fecha. También puede pedir cuotas de partidos futuros cuya cuota persistida ya venció. |
| Evaluación | 0 | Reutiliza datos persistidos; no llama API-Football. |

El piso nominal es `96 × (1 + 1) = 192` solicitudes diarias para captura y actualización. No es un máximo. Una aproximación útil es:

```text
96 × [2 + cuotas_captura + cuotas_actualizacion
       + 2 × partidos_en_vivo_o_finalizados
       + fixtures_por_id_revalidados
       + 2 × partidos_manuales_consultados_por_equipo]
```

Los términos variables son promedios por ejecución. Los reintentos de workflow pueden multiplicar una ejecución hasta por tres cuando el error se clasifica como reintentable. La cifra real debe medirse en el registro diario antes de activar producción.

## Caché y deduplicación existentes

- Respuestas `fixtures` por fecha: 6 minutos en memoria del proceso.
- `fixtures` por ID: 45 segundos; `fixtures` por team/fecha: 15 minutos.
- Estadísticas y eventos: 6 minutos en caché de respuestas y 60 segundos en caché de estadísticas por fixture.
- Cuotas: caché de proceso de 3 horas para respuesta válida y de 60 segundos tras error; además, la aplicación reutiliza cuotas persistidas durante 3 horas.
- `obtener_resultados_partidos` elimina duplicados de consulta por `(team_id, fecha, season)` dentro de una ejecución. Los fixtures se deduplican por ID.
- Las cachés en memoria no coordinan instancias serverless ni garantizan persistencia entre invocaciones. Las cuotas almacenadas sí sobreviven reinicios, pero dos jobs paralelos pueden consultar el mismo fixture antes de guardar.

## Control coordinado añadido

Cada llamada efectiva a API-Football reserva atómicamente una unidad en `edge-latam/api_quota_state.json` usando ETag de Blob. El ledger conserva contadores diarios por proceso (`captura_prepartido`, `actualizacion_resultados`, `evaluacion`, `lista_publica` y otros), el uso por minuto, las últimas cabeceras, alertas emitidas y bloqueos por 429. Las respuestas cacheadas no reservan solicitud nueva.

Se leen `X-RateLimit-Requests-Limit`, `X-RateLimit-Requests-Remaining`, `X-RateLimit-Limit` y `X-RateLimit-Remaining`. Se emite una alerta estructurada al cruzar 60%, 80% y 90% del límite diario o por minuto. Al llegar al 90%, las solicitudes automáticas siguientes se suspenden. Un 429 con remanente diario cero bloquea hasta el siguiente día UTC; con remanente por minuto cero, hasta el siguiente minuto. Si el proveedor no distingue el motivo, aplica `API_FOOTBALL_429_COOLDOWN_SECONDS` (60 por defecto).

En Vercel, la falta de Blob compartido bloquea la consulta antes de llamar al proveedor (`API_QUOTA_COORDINATION_UNAVAILABLE`); no cae a contadores locales aislados. En local, sin Vercel ni Blob, los tests y desarrollo usan un contador en memoria, que solo coordina ese proceso. El ledger compartido añade lecturas y escrituras Blob por solicitud API y debe incluirse en la revisión de costos.

Las cabeceras solo se conocen después de una respuesta. El contador coordina las instancias de EDGE-LATAM, pero no puede reservar cuota frente a otros consumidores que utilicen la misma API key fuera de esta aplicación; el remanente recibido en la respuesta actualiza el presupuesto observado.

## Activación y despliegues

- El workflow conserva schedule cada 15 minutos y push a `main`, pero cada job exige `vars.EDGE_AUTOMATIONS_ENABLED == 'true'`. Si esa variable falta, los jobs se omiten.
- La ejecución manual también exige seleccionar `authorize_production=true`; el valor inicial es `false` y la variable de activación debe ser `true`.
- No hay `pull_request` ni push de ramas feature en el workflow.
- `vercel.json` no declara Vercel Cron. Un Preview puede desplegarse si así está configurada la integración Git de Vercel. El código bloquea las solicitudes API-Football en Preview antes de leer la clave, reservar cuota o llamar a la red; `API_AUTOMATIONS_PREVIEW_ENABLED` no anula el bloqueo. Preview tampoco puede inicializar clientes Blob.
- Antes de autorizar producción, verificar que `EDGE_AUTOMATIONS_ENABLED` no esté ya en `true`, revisar `EDGE_BASE_URL`, confirmar Blob compartido y comprobar el nuevo ledger. No se modificaron variables remotas como parte de esta intervención.

## Validación local

`python3 backend/test_api_quota.py` simula límites y cabeceras, los umbrales, 429, conflicto ETag, falta de Blob en Vercel y bloqueo Preview. Los tests no llaman API-Football ni escriben Blob real.

La liquidación de tarjetas puede hacer una consulta adicional y condicional a `fixtures/players` para partidos finalizados cuando estadísticas agregadas/eventos no resuelven amarillas o rojas, o presentan un conflicto. No se hace esa consulta cuando agregados y eventos ya concuerdan. La petición pasa por la misma reserva coordinada de cuota y errores de cuota detienen la operación. `fixtures/players` usa caché de proceso de 6 minutos; no hay garantía de caché compartida entre instancias serverless. Ese coste condicional debe incluirse en presupuestos futuros.
