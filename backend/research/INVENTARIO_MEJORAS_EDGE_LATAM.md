# EDGE-LATAM — Inventario acumulativo de mejoras y pendientes

**Corte:** C1 local, tras B4.3. **Versión matemática productiva protegida:** V1. No implica despliegue ni autorización de cambios productivos.

## Estado productivo preservado

- Motor V1, distribuciones, ecuaciones, parámetros, ponderaciones, shrinkage y umbrales: sin cambios en B2–B4.3.
- Interfaz, selector de ligas, histórico productivo, Blob y automatizaciones: no modificados por estos experimentos.
- B1/B1.1: procedencia, snapshot inmutable, cuarentenas, separación de datos legacy/prospectivos, control de conflictos y calibración temporalmente elegible.
- Preview: dataset sintético aislado y bloqueos de proveedores/almacenamiento se conservan de etapas anteriores.
- Control de API-Football: presupuesto/cuota y protección ante errores permanecen sin cambios; B4.3 no hizo llamadas externas.
- El HTTP 503 de producción continúa sin causa raíz demostrada.

## Evidencia e investigación

- **B2/B2.3:** recuperación retrospectiva con identidad, fecha de recuperación y procedencia; datos de investigación separados del histórico oficial original. No reconstruye snapshots prepartido.
- **B4.1:** conjunto de 6.807 fixtures 2022–2026. Fuente `b4_1_dataset_20261229T044125Z.json`, SHA-256 `18d39979ca4d9a0ce4ad9d5efb982c0c6ee20b0626f30d42e5710495789eace1`.
- **B3/B3.1/B4.2/B4.3:** estudios retrospectivos y exploratorios; 2025–2026 ya se inspeccionó. No constituyen holdout confirmatorio ni prueban rentabilidad.
- **B4.3:** verificó replay V1 en 4.213 filas de objetivos; máxima diferencia archivada en lambdas y 1X = 0.0 bajo entradas fechadas y sin perfiles de corte no verificable.
- **Tarjetas B4.3:** agregados de equipo, jugadores y eventos revisados por separado para amarillas/rojas. Nulos solo se resuelven mediante consenso por equipo; conflictos y payloads incompletos siguen excluidos. Amarillas y rojas no se confunden con la regla comercial de una casa.
- **Variables antecedentes B4.3:** tiros totales, tiros bloqueados, posesión y faltas históricas; equipo y competición se separan, y solo se admiten fechas hasta kickoff menos 48 h. Modelos se ajustan con predicciones OOF de 2024 y se congelan para el tramo retrospectivo 2025–2026.
- **Métricas antiguas:** auditoría detectó que los p de B4.2 se llamaban “p bootstrap” pero eran masa de signo de réplicas no centradas. Hay discrepancias puntuales con intervalos percentiles. No usarlos como pruebas inferenciales; B4.3 usa pruebas centradas para comparaciones nuevas.

## Artefactos experimentales

- Consolidado B2–B4.3: `B4_3_INFORME_CONSOLIDADO.md`.
- Métricas, protocolos, coeficientes, familias de pruebas, cuarentenas y cobertura: `b4_3_closeout_20261229.json`.
- Predicciones B4.3 y filas individuales de shrinkage, covariables y reconstrucción: `b4_3_predictions_20261229.json`.
- Ejecutor base de cierre: `run_b4_3_close.py`.
- Reanálisis focal de covariables/faltas y Holm, sin volver a ejecutar las secciones ya calculadas: `recompute_b4_3_covariates.py`.
- Pruebas: `test_b4_3_close.py`.
- B4.2, B3/B3.1 y datasets previos permanecen preservados.

## Conclusiones de investigación

- **Goles:** V1 conserva la referencia. La fuerza temporal seleccionada solo con 2024 es hipótesis de sombra; mejora retrospectiva descriptiva, sin confirmación independiente.
- **Doble oportunidad 1X:** conservar V1; no se observó una mejora prospectiva confirmada.
- **Córners:** covariables históricas generan una diferencia pequeña en la muestra revisada, sensible a calibración y multiplicidad; no se integra.
- **Tiros a puerta:** sin beneficio consistente de las covariables examinadas; conservar V1.
- **Amarillas/rojas:** el conteo reconstruido amplía cobertura, pero no permite afirmar equivalencia de liquidación. No integrar. Faltas históricas no agregan evidencia clara al V1 de tarjetas.
- **Economía:** cuotas históricas pareadas y verificables insuficientes; no hay EV, ROI ni CLV calculables.

## Pendiente antes de cualquier promoción a producto

1. Desde 2027, capturar y versionar probabilidades prospectivas, mercado/línea exacta, modelo, timestamp anterior al kickoff y resultado oficial disponible.
2. Registrar cuotas reales pareadas de ambos lados, casa/fuente, periodo y reglas exactas; no completar cuotas históricas retrospectivamente.
3. Ejecutar candidatos en sombra, manteniendo V1 como control sin mostrar recomendaciones alteradas al usuario.
4. Fijar de antemano un único endpoint de evaluación por candidato/mercado, corrección de multiplicidad y bootstrap por bloques temporales; guardar predicciones individuales inmutables.
5. Validar calibración, Brier/Log Loss y estabilidad en una muestra prospectiva independiente; validar economía solo con cuotas verificadas.
6. Investigar aparte la causa productiva del 503 con evidencia operativa, sin atribuirla a los estudios sintéticos.
7. Solicitar autorización explícita antes de cambiar fórmulas, configuración, interface, automatizaciones, almacenamiento o producción.

## Publicación

No se creó commit ni se hizo push, merge o despliegue. Los artefactos son locales en `backend/research/`. El histórico local preexistente queda fuera del alcance.

## C1 — Consolidación local preparada (sin publicar)

**Estado del corte:** cambios locales aún no versionados; el inventario de Git muestra `892835b` como HEAD, un commit por delante de `origin/repair/automation-isolation` (`57024e9`). No hay commit C1. La modificación preexistente de `backend/historico_partidos.json` sigue fuera del alcance y no forma parte de staging.

### Cambios locales de producto que sí son C1

- `backend/card_quality.py` y `backend/api_football.py`: se preservan amarillas y rojas como medidas distintas; un valor nulo no pasa a cero por defecto. Agregados, jugadores y eventos se cotejan por equipo. Un conflicto numérico queda sin total combinado verificable. `fixtures/players` solo se pide para fixture finalizado cuando las fuentes agregadas/eventos quedan incompletas o discrepantes; usa el transporte y la reserva de cuota existentes. Si el guard de cuota falla, la operación se detiene.
- `backend/api_football.py`: registra `consultado_en` UTC en cada resultado recibido; esto es hora de observación/consulta, no hora original en que el proveedor publicó el dato.
- `backend/evaluacion.py`: snapshots retienen la probabilidad sin margen disponible de 1X como referencia descriptiva, pero la comparación económica sigue `NO_EVALUABLE` sin identidad/periodo/reglas y cuotas requeridas. El candidato experimental se guarda en `modelos_sombra` aparte y obtiene métricas separadas, sin entrar en señales, calibración ni métricas económicas V1.
- `backend/modelo_sombra_goles.py`: candidato de goles B4.3 congelado, versionado y limitado a cuatro ligas conocidas; exige 100 partidos de liga con resultado oficial e historia hasta kickoff menos 48 horas. No modifica la predicción ni recomendación V1 y no se publica en la respuesta pública.
- `backend/main.py`: el candidato se registra en la captura, forma parte de los campos inmutables del snapshot y se oculta de la lista pública. El valor se produce localmente a partir de historial archivado, sin petición externa adicional.
- Tests locales focalizados: `backend/test_card_quality.py` (7), `backend/test_modelo_sombra_goles.py` (3), más regresiones en `test_api_football.py` y `test_evaluacion.py`. Resultado focal: 17/17 (7 + 3 + suite evaluación 7), previo a la corrida integral C1.

### Denominador de la reconstrucción de tarjetas B4.3

`n=3.403` significa **3.403 IDs de fixture únicos para los que el replay retrospectivo del objetivo estadístico combinado amarillas + rojas Over 4.5 quedó calculable después de la reconstrucción conservadora**, desde las filas `card_v1_predictions_after` del artefacto B4.3. Antes, con el agregado disponible sin reconstrucción, el replay contaba 1.092. El universo de auditoría de payloads era 6.807; 3.403 no es el universo bruto, no son apuestas emitidas prospectivamente, no son 3.403 predicciones archivadas antes del kickoff y no demuestra equivalencia con liquidaciones de casas. En la evaluación 2025–2026 el test descrito tiene 2.257 fixtures evaluables (y el análisis estrictamente pareado antes/después usa 670).

### Estado de integración y límites

- Código productivo histórico de la rama previa sigue siendo el punto de referencia; los cambios C1 están en el árbol local, sin commit ni publicación. El código de V1 (`modelos_probabilidad.py`, `valor.py` y sus parámetros/distribuciones/umbrales) no se modifica.
- Los artefactos B2–B4.3, inventarios, ejecutores y pruebas se conservan en `backend/research/`, mayoritariamente sin versionar en este checkout. Son datos e investigación retrospectiva, no datos productivos ni snapshots prepartido. Algunos payloads son voluminosos; no se deben agregar con staging amplio.
- La guía `API_FOOTBALL_QUOTA.md` se corrigió en C1: Preview no tiene un override que habilite API y se documenta el coste condicional de auditoría de jugadores.
- Persistencia, ETag, reintentos acotados de concurrencia, control de cuota y aislamiento Preview provienen de commits previos; esta fase no los reescribe. La causa productiva histórica HTTP 503 continúa sin evidencia concluyente.
- El flujo público `/api/partidos` conserva su comportamiento preexistente, incluido guardar/actualizar histórico según la ruta actual. Esto no se presenta como una arquitectura producción de solo lectura.
- Sigue pendiente una validación integral en un nuevo Preview. Crear ese Preview exige publicar la rama y que Vercel lo construya, acciones no autorizadas en este corte. Antes, revisar el diff local completo, pasar todas las suites, y excluir el histórico modificado y los datasets research no seleccionados de staging.
