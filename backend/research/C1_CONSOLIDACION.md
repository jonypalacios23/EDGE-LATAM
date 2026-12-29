# EDGE-LATAM — C1: consolidación local del producto

**Fecha:** 2026-12-29. **Estado:** C1 consolidado en la rama local por el commit C2 que se informa al propietario; sin push, merge ni despliegue. **V1** sigue siendo el motor de señales de los cinco mercados.

## Estado del repositorio

- Rama: `repair/automation-isolation`.
- HEAD: `892835b` (`Close B1 scientific integrity safeguards and evidence gates`), local, 1 commit por delante de `origin/repair/automation-isolation` (`57024e9`). `main`/`origin/main`: `195dbfe`.
- El commit C2 consolida los cambios C1 y dos documentos sin incluir histórico ni datasets. El archivo `backend/historico_partidos.json` ya figuraba modificado antes de C1; permanece fuera de los cambios C1/C2. Su SHA-256 observado al cierre es `2debca9edbff28a19e71e9893ef71ab12850a50d39a50257a16e51ab1aef1eeb`, igual al registrado antes de B4.
- Los datasets, informes, ejecutores y pruebas B2–B4.3 residen en `backend/research/` local, mayormente sin versionar. Se incluyen solo el inventario y este informe; datasets, payloads, ejecutores y pruebas experimentales no forman parte del commit. Hay payloads voluminosos; no usar staging amplio.

## Integración examinada

### Información de tarjetas

Se añadió una capa pura `backend/card_quality.py` y se integró en `backend/api_football.py`. Córners y tiros a puerta se conservan como estadísticas agregadas existentes. Para disciplina se guardan amarillas y rojas separadas, por fixture/equipo y procedencia. `None`, ausente y cero no se equiparan. Estadísticas agregadas y eventos se cotejan; jugadores se consultan mediante `fixtures/players` solo en finales con fuente incompleta o discrepancia. Si dos fuentes disponibles discrepan, se deja el valor en conflicto/no resuelto, sin “voto mayoritario”. Errores de cuota detienen la operación.

La elección condicional reduce consultas, pero no prueba una coincidencia de tres fuentes en los casos donde agregado y eventos ya concuerdan. La salida identifica cuáles fuentes se consultaron; ampliar a cotejo de jugadores en cada final necesitaría presupuesto de cuota y aprobación. Los totales de tarjetas no implican equivalencia con la liquidación de una casa: periodo, acumulación de segunda amarilla, roja y reglas de mercado siguen sujetos a verificación.

El denominador B4.3 `3.403` es el número de IDs de fixture únicos con replay retrospectivo calculable de V1 para el objetivo estadístico de tarjetas combinadas Over 4.5 (`card_v1_predictions_after`). Proviene de 6.807 payloads auditados; no son capturas prepartido auténticas ni liquidaciones comerciales. El corte 2025–2026 contiene 2.257 casos evaluables; la comparación estrictamente pareada anterior/posterior usa 670. La reconstrucción no fue agregada al histórico oficial.

### Candidato de goles en sombra

`backend/modelo_sombra_goles.py` implementa el candidato congelado B4.3 `B43-GOALS-TEAMFORCE-2024-SELECTED`, versión `edge-latam-b43-goals-shadow-r1`. Calcula Over 2.5 con fuerza de liga/equipo y localía, shrinkage histórico y corte estricto de 48 horas; exige liga configurada y al menos 100 antecedentes verificables. Solo usa el marcador oficial existente, excluye filas con conflicto/cuarentena y no consume API.

`backend/main.py` lo agrega al registro de captura únicamente como `modelos_sombra`. Se incluye en la huella/inmutabilidad del snapshot, no se devuelve en la respuesta pública y no reemplaza picks V1. `backend/evaluacion.py` separa resultados/métricas sombra de V1, calibración y métricas económicas. No se agregan cuotas, stake ni recomendaciones del candidato.

### Captura prospectiva / evidencia económica

Los snapshots existentes conservan `fixture_id`, `modelo_version`, `integridad_version`, timestamp UTC de captura, mercados/linea, probabilidades archivadas, cuota ofrecida cuando existe, casa/IDs, timestamp de cuota, probabilidad sin margen si procede, edge y EV disponible en el pick, resultado y origen. Los resultados de proveedor ahora también registran `consultado_en` UTC. Los campos ausentes siguen nulos/no evaluables: no se reconstruyen cuotas, publicación original de un resultado ni reglas de liquidación.

La implementación **no garantiza que toda captura tenga cuota real, mercado emparejado o regla de settlement verificada**. Por diseño B1 conserva snapshots probabilísticos sin cuotas; la economía queda `NO_EVALUABLE` cuando faltan correspondencias exactas. La disponibilidad de probabilidad justa de 1X se preserva en el snapshot, sin convertirla por sí sola en evaluación económica.

## Protecciones preservadas y estado operativo

- ETag/concurrencia, conflictos de snapshot, idempotencia, errores de persistencia visibles y separación de legacy/prospectivo permanecen desde la rama previa.
- El candado Preview bloquea proveedor/API y almacenamiento antes de inicializar credenciales/clientes; el override de entorno no lo anula; cron queda bloqueado. Dataset sintético congelado y HTML permanecen como artefactos Preview existentes.
- API-Football conserva el ledger coordinado, cabeceras, límites configurables, alertas 60/80/90, manejo 429 y suspensión automática; la revisión añade posible consulta `fixtures/players` solo de modo condicional y bajo el mismo control. La guía de cuota fue corregida para retirar la afirmación incorrecta de que un env var habilita API en Preview.
- Los workflows siguen condicionados a autorización; jobs separados. No se activó ni corrió un proceso productivo. La causa raíz del incidente HTTP 503 histórico sigue sin demostración concluyente.
- El GET público `/api/partidos` mantiene el efecto lateral preexistente de persistir/actualizar histórico cuando la ruta corre en producción. C1 no pretende convertir la consulta pública en lectura pura.

## Pruebas y verificaciones

Se ejecutaron los 21 scripts `test_*.py` bajo `backend/`, incluyendo investigación B2–B4.3: **21/21 scripts aprobados y 207/207 casos según los contadores de cada suite**. B4.3 necesitó invocación con raíz del repositorio en `PYTHONPATH`; bajo esa ruta pasó 9/9. También pasaron `python3 -m compileall -q backend`, parseo de `vercel.json` y `backend/ligas_habilitadas.json`, y `git diff --check`. Tests de proveedor usan mocks/fixtures locales; no se hicieron consultas API ni operaciones Blob.

La suite incluye H-01–H-15/B1, cuota, concurrencia y almacenamiento simulado, aislamiento Preview, HOTS 14/14, ejecutores B2, investigaciones B3/B4, tarjetas, y sombra de goles. El contador agregado 207/207 excluye cadenas `peticiones consumidas X/Y` que el primer extracto automatizado confundió con conteos de pruebas de B2.3.

## Archivos con cambios C1

- Código: `backend/api_football.py`, `backend/evaluacion.py`, `backend/main.py`, nuevos `backend/card_quality.py` y `backend/modelo_sombra_goles.py`.
- Pruebas: `backend/test_api_football.py`, `backend/test_evaluacion.py`, nuevas `backend/test_card_quality.py`, `backend/test_modelo_sombra_goles.py`.
- Documentación: `API_FOOTBALL_QUOTA.md`, este informe y `backend/research/INVENTARIO_MEJORAS_EDGE_LATAM.md`.
- Excluido e intacto respecto al trabajo C1: `backend/historico_partidos.json`, V1 matemático, interfaz, selector, Preview dataset, Blob y workflows.

## Preparación de revisión en Preview

No hay URL nueva ni build de Preview, porque no se publicó la rama. Antes de publicar: revisar `git diff` archivo por archivo; confirmar que no se incluyan el histórico ni payloads research; crear el Preview seguro de la rama, conservar protección de acceso y verificar variables Preview sin exponer valores. La aceptación debe revisar los cambios C1 de tarjetas y que el panel no publique resultados sombra; después ejecutar pruebas automatizadas contra Preview con proveedores bloqueados. Production debe seguir en V1 y los cron desactivados hasta aprobación independiente.

## Actualización y reversión

La versión candidata debe ser una rama/Preview, nunca una promoción directa. Guardar SHA de la versión candidata, comprobar datos/HTML sintéticos, validar cada endpoint de lectura segura, revisar logs sin secretos y confirmar bloqueos de proveedor/Blob/cron. La reversión consiste en retirar/ignorar el Preview candidato y volver a la versión de Production existente; no restaurar ni sobrescribir históricos, y no requiere tocar Blob. Un eventual rollback productivo posterior deberá ser una decisión aparte, con versión desplegada previa y controles de automatización verificados.

## Pendientes/bloqueos

1. Los campos de cuotas emparejadas y reglas exactas no están garantizados para cada mercado; sin ello no se afirma valor económico ni rentabilidad.
2. La consulta de jugadores para toda final podría detectar discrepancias adicionales, pero requiere presupuestar consumo; ahora solo es condicional.
3. Candidatos B4.3 son retrospectivos. El candidato de goles puede evaluarse en sombra prospectiva, pero no se ha creado una muestra prospectiva 2027 aún.
4. Publicar requiere autorización futura. No se hicieron push, merge, despliegue o activación.
5. No se ha demostrado la causa raíz del HTTP 503 histórico productivo.

**Veredicto:** los cambios locales están listos para revisión funcional en un Preview seguro, con observaciones sobre cuotas/reglas y cotejo de tres fuentes de tarjetas. No constituyen validación económica ni autorización de producción.
