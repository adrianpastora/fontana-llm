[English](REVIEW.md) | Español

# Revisión: estado actual, limitaciones conocidas y backlog

Este documento es el lugar donde guardamos notas honestas sobre lo que está
bien, lo que no y lo que abordaríamos a continuación. Está pensado para quien
se plantee contribuir o ejecutar Fontana en producción; no es un changelog, el
historial real vive en `git log`.

## 1. Estado actual

Fontana está listo para producción en un despliegue autoalojado de un solo
equipo detrás de un proxy inverso. La matriz completa de lo que incluye:

- **Enrutado y respaldo (fallback)**: despacho multiproveedor, puntuación de
  latencia basada en EMA, penalización por fiabilidad, reparto de carga
  consciente de la concurrencia, circuit breaker de ventana deslizante por
  usuario, y tratamiento robusto de respuestas 200 vacías, motivos de fin por
  filtrado de contenido y bloqueos de stream.
- **Fiabilidad**: reserva atómica dentro de una función plpgsql de Postgres
  (segura con varios pods), límite de peticiones por cliente, cuarentena que se
  cura sola y aislamiento por usuario de las claves de proveedor.
- **Rendimiento**: métricas de Prometheus con cardinalidad acotada, consultas
  de ordenación por lotes (3 por petición en lugar de 2×N), caché TTL de
  estrategias, contadores de límite de peticiones en memoria, streaming con un
  único commit al final de la petición y seguimiento de peticiones en curso por
  `(user, provider)`.
- **Seguridad**: token de bootstrap de un solo uso para el asistente de
  configuración, secreto JWT independiente de la clave maestra de cifrado,
  límite de intentos de login, topes de tamaño de cuerpo e imagen, protección
  SSRF en `image_url`, cuerpos de error de proveedor saneados, cabeceras de
  seguridad estrictas, CORS cerrado por defecto y tests para las rutas
  sensibles en seguridad.
- **Observabilidad**: logs JSON estructurados con IDs de petición, `/metrics`
  de Prometheus y dashboards de Grafana bajo el perfil de compose
  `observability`.
- **Tests**: 272 tests de pytest repartidos en categorías de unidad,
  integración, E2E, streaming y seguridad. Unos pocos se ejecutan sin Docker;
  el resto usa testcontainers contra un Postgres real.

## 2. Limitaciones conocidas

Son compromisos conscientes, no errores. Si alguno te perjudica, abre una
incidencia con un caso de uso concreto y valoraremos el coste de cambiarlo.

**Postgres es obligatorio.** Se consideró SQLite, pero la historia de bloqueos
explícitos y los requisitos multihost apuntaron a Postgres. No hay un modo de
binario único ni de base de datos embebida.

**Las tablas de eventos no están particionadas.** `usage_events` crece de forma
lineal con el tráfico; la purga periódica la recorta a 90 días, pero una
instancia muy ocupada seguirá viendo cómo la tabla alcanza decenas de GB con el
tiempo. Ya existen agregados diarios para que el dashboard de analítica siga
siendo rápido. Consulta el elemento del backlog más abajo.

**No hay chart de Helm.** Docker Compose es la vía de despliegue soportada.
Ejecutar en Kubernetes es posible (monta el volumen de datos, ejecuta
`alembic upgrade head` como hook previo al despliegue, apunta varias réplicas
al mismo Postgres), pero no incluimos manifiestos.

**La estrategia auto es heurística.** Reconoce el idioma y es rápida, pero de
vez en cuando elegirá `fastest` cuando una persona elegiría `reasoning`.
Sustituirla por un pequeño modelo clasificador está en el backlog.

**No hay seguimiento de costes.** Los recuentos de tokens se guardan en
`usage_events`, pero no existe un mapeo integrado de `(provider, model) →
precio`. Puedes calcularlo tú mismo a partir de la tabla `usage_events`.

**El perfil de observabilidad es opcional.** Prometheus y Grafana vienen
desactivados por defecto (`profiles: ["observability"]`). La aplicación expone
`/metrics` en cualquier caso, así que puedes apuntar un Prometheus externo a
ella.

**No hay caché semántica.** Cada petición llega a un proveedor. Una caché de
hash de prompt → respuesta evitaría los duplicados, pero todavía no se ha
construido.

**El frontend es HTML plano + JS puro.** Sin paso de compilación, sin
componentes, sin framework. Es deliberado (mantiene el panel pequeño y
mantenible), pero si quieres ampliar la interfaz de forma significativa lo
notarás. La estructura de los componentes está documentada en
[DEVELOPMENT.es.md § 6](DEVELOPMENT.es.md#6-el-frontend).

## 3. Decisiones de diseño que conviene conservar

Cosas que parecen arbitrarias pero son esenciales:

- **Patrón repositorio + frontera de DTOs.** Las sesiones están acotadas a una
  petición HTTP, pero el orquestador y los tests quieren pasar la
  configuración de los proveedores sin preocuparse del estado de la sesión. Los
  DTOs nos desacoplan de eso. El coste es una conversión `_row_to_dto`, barata.
- **El enum `ErrorKind` y su división entre benignos y no benignos.** Es lo que
  hace fiable el seguimiento de la salud: los límites de peticiones pasan al
  respaldo sin disparar el breaker, los filtros de seguridad pasan al respaldo
  como benignos, y los errores de parseo y de servidor sí lo disparan. No pierdas
  esta distinción.
- **`freeai_try_reserve` se queda en plpgsql.** «Comprobar e insertar de forma
  atómica en una sola sentencia» es el enfoque correcto para la seguridad con
  varios pods. No muevas la lógica de reserva a Python: reintroducirás la
  condición de carrera.
- **Sin singletons a nivel de módulo.** Todo fluye por `app.state` y
  `Depends(...)`, lo que simplifica los tests. Conserva eso.
- **Testcontainers para los tests de integración.** Es lento de arrancar, pero
  reproducible y aislado. No añadas una base de datos de desarrollo compartida.
- **Clave maestra separada del secreto JWT.** La filtración de uno no debe
  comprometer al otro. Viven en archivos distintos (`.master_key` y
  `.jwt_secret`) con rutas de rotación distintas.

## 4. Backlog (deseable, no bloqueante)

Son los elementos que abordaríamos a continuación. Los pull requests son
bienvenidos; abre antes una incidencia para coordinar el enfoque.

1. **Particionado de tablas para `usage_events` y `rate_events`.** Particiones
   mensuales con borrado automático tras la ventana de retención. Lo más limpio
   es usar `pg_partman`.
2. **Chart de Helm / manifiestos de K8s.** StatefulSet para Postgres (o apuntar
   a un Postgres gestionado), Deployment para la aplicación, HPA opcional,
   PodDisruptionBudget y ServiceMonitor para Prometheus Operator.
3. **Router-LLM para la estrategia `auto`.** Sustituir las heurísticas por una
   llamada a un clasificador Llama-8B. Solo merece la pena si la precisión de
   las heurísticas llega a ser un problema medido.
4. **Seguimiento de costes.** Una tabla `(provider, model) →
   price_per_1k_tokens` sembrada con los precios publicados; un endpoint de
   informe mensual.
5. **Caché semántica.** Una caché de prompts basada en embeddings en Redis con un
   umbral de similitud. Evita llamar al proveedor para prompts casi duplicados.
   Ojo con la privacidad: requiere aceptación expresa por cliente.
6. **CI de extremo a extremo con tests.** El repositorio tiene un workflow de
   despliegue pero ningún job de tests en GitHub Actions: la suite completa se
   ejecuta en local antes de cada push. Un fork que quiera ir más rápido debería
   añadir uno.
7. **Registro de auditoría.** Cada acción de administración en una tabla
   persistente, visible desde la interfaz. Ahora mismo las acciones de
   administración solo quedan en los logs estructurados.

## 5. Dónde mirar cuando algo falla

- **Los contadores de límite de peticiones parecen incorrectos.** Empieza por
  [OPERATIONS.es.md § 6](OPERATIONS.es.md#6-solución-de-problemas): la mayoría de
  los informes se deben a peticiones canceladas que no revertían su reserva, algo
  que ya está resuelto, aunque siguen apareciendo casos límite.
- **Un proveedor entra una y otra vez en cuarentena.** La tabla
  `provider_stats` tiene los recuentos de fallos recientes; la clasificación de
  `ErrorKind` decide si un fallo fue benigno. Consulta `usage_events` para ver
  el kind.
- **Algo va lento.** Revisa los histogramas
  `freeai_http_request_duration_seconds` de Prometheus; después afina con el
  request-id en los logs JSON.
