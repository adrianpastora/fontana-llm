[English](ARCHITECTURE.md) | Español

# Arquitectura

> Si cambias las capas, el flujo del orquestador o el esquema de la base de
> datos, actualiza este documento en el mismo pull request.

## 1. Objetivos y no objetivos

**Objetivos**
- Exponer un único endpoint compatible con OpenAI que enrute cada petición al
  mejor proveedor de capa gratuita disponible en ese momento.
- Poder ejecutarse con varios workers o varios pods sin problemas, por lo que el
  estado no puede vivir en la memoria del proceso.
- Proteger las cuotas: no sobrepasar nunca el límite de peticiones de un
  proveedor por culpa de una condición de carrera.
- Fallar con elegancia: clasificar los errores y pasar al respaldo (fallback)
  cuando tenga sentido; rendirse cuando no.
- Mantener el frontend y la superficie de administración utilizables sin paso de
  compilación.

**No objetivos**
- No somos una pasarela de LLM con facturación, gestión de equipos ni
  presupuestos por usuario. Una misma instalación admite varios usuarios
  autenticados, cada uno con sus propias claves de proveedor cifradas, pero las
  claves de API de cliente de entrada limitan *quién* puede llamar, no aplican
  un gasto por usuario.
- No sustituimos los paneles de los propios proveedores: su analítica es más
  precisa que la nuestra.
- No optimizamos ni transformamos los prompts. Entra contenido, sale contenido.

## 2. Vista por capas

```
 ┌─────────────────────────────────────────────────────────────┐
 │                        HTTP surface                          │
 │   fastapi app  •  middleware (req id, metrics)  •  CORS      │
 │   routes in main.py  —  dep-inject sessions & orchestrator   │
 └─────────────────────────────────────────────────────────────┘
                 │ Depends(get_session)  Depends(require_*)
                 ▼
 ┌─────────────────────────────────────────────────────────────┐
 │                     Application services                    │
 │   Orchestrator         │ AutoStrategy detector               │
 │   • rank candidates    │ • detects language (EN/ES/FR/DE/PT) │
 │   • reserve slot       │ • picks coding/reasoning/vision/... │
 │   • retry transient    │                                      │
 │   • write usage event  │ Security                            │
 │   • emit metrics       │ • require_admin / require_client    │
 │                        │ • per-client rpm (pg advisory lock) │
 └─────────────────────────────────────────────────────────────┘
                 │ repositories receive an AsyncSession
                 ▼
 ┌─────────────────────────────────────────────────────────────┐
 │                      Repositories                           │
 │  ConfigRepository  │ RateRepository   │ UsageRepository      │
 │  StrategyRepository│ ClientRepository │                      │
 │  (all return DTOs, never ORM rows)                           │
 └─────────────────────────────────────────────────────────────┘
                 │ SQLAlchemy 2.0 async + asyncpg
                 ▼
 ┌─────────────────────────────────────────────────────────────┐
 │                         Postgres                            │
 │   13 tables • plpgsql fn `freeai_try_reserve`  • Alembic     │
 └─────────────────────────────────────────────────────────────┘

                 ▲ httpx.AsyncClient (shared, pooled)
                 │
 ┌─────────────────────────────────────────────────────────────┐
 │                   Provider adapters                         │
 │  OpenAICompatibleProvider (groq, mistral, openrouter,       │
 │                            nvidia)                          │
 │  GeminiProvider (Google v1beta)                              │
 │  CohereProvider (v2/chat)                                    │
 │  — all return ProviderResponse / yield StreamChunk           │
 │  — raise typed ProviderError with ErrorKind enum             │
 └─────────────────────────────────────────────────────────────┘
```

### Mapa de módulos

| Directorio | Función |
|---|---|
| [backend/app/main.py](../backend/app/main.py) | Aplicación FastAPI, lifespan, middleware, rutas. Punto de entrada. |
| [backend/app/settings.py](../backend/app/settings.py) | `pydantic-settings`: única fuente de verdad de la configuración. |
| [backend/app/orchestrator.py](../backend/app/orchestrator.py) | Lógica a nivel de petición: ordenar, reservar, despachar, reintentar, pasar al respaldo, emitir. |
| [backend/app/auto_strategy.py](../backend/app/auto_strategy.py) | Detector heurístico de idioma e intención para `strategy: "auto"`. |
| [backend/app/security.py](../backend/app/security.py) | Token de administración y dependencias de autenticación por cliente. |
| [backend/app/crypto.py](../backend/app/crypto.py) | Cifrado Fernet de las claves de API guardadas en reposo. |
| [backend/app/logging_config.py](../backend/app/logging_config.py) | Configuración de structlog y conexión de contextvars. |
| [backend/app/metrics.py](../backend/app/metrics.py) | Contadores e histogramas de Prometheus. |
| [backend/app/schemas.py](../backend/app/schemas.py) | Modelos Pydantic de petición/respuesta para la superficie HTTP. |
| [backend/app/db/](../backend/app/db/) | Motor, modelos ORM, `Depends(get_session)`. |
| [backend/app/repositories/](../backend/app/repositories/) | Capa de acceso a datos tipada. Devuelve DTOs. |
| [backend/app/providers/](../backend/app/providers/) | Un adaptador por proveedor externo; base compartida y mixin compatible con OpenAI. |
| [backend/alembic/versions/](../backend/alembic/versions/) | Migraciones del esquema y la función plpgsql de reserva. |
| [backend/app/decisions/](../backend/app/decisions/) | Modelos de decisión (TypeSafe System One): selección de cadena y rutas (`router_core.py`), huellas (fingerprints), calibración isotónica, mapas aprobados, muestreo en sombra (shadow), la cola de trabajos en Postgres y el worker. Consulta [DECISIONS.es.md](DECISIONS.es.md). |
| [backend/app/routers/decisions.py](../backend/app/routers/decisions.py), [decisions_admin.py](../backend/app/routers/decisions_admin.py) | Endpoints `/typesafe/v1/*` de cara al cliente y la API del panel `/api/decisions/*`. |
| [frontend/](../frontend/) | Sala de control en HTML/CSS/JS puros, sin paso de compilación. |
| [deploy/](../deploy/) | Aprovisionamiento de Prometheus y Grafana para el perfil de compose `observability`. |

### Modelos de decisión

Las peticiones de decisión (`/typesafe/v1/systemone`) no pasan por el
orquestador de chat. Usan un **registro de proveedores aparte**
(`DECISION_REGISTRY` / `build_decision_provider` en `backend/app/providers/`):
los proveedores de decisión (Cloudflare, Liquid, Perplexity, TypeSafe y las
rutas de decisión de OpenRouter) implementan `decision_base`, no
`BaseProvider`, y sus filas de cuota se guardan con `kind = 'decision'`, de modo
que nunca comparten contadores con las rutas de chat (la función SQL
`freeai_try_reserve` recibe un parámetro `p_kind`).
`backend/app/decisions/router_core.py` construye las rutas candidatas para el
modelo principal y después para cada respaldo de la cadena del usuario; las
rutas de pago solo son candidatas cuando se nombran en el campo `providers` de
la entrada de la cadena o cuando el modelo no tiene ninguna ruta gratuita en el
catálogo.

La calibración es asíncrona. Una muestra en sombra (shadow; una llamada extra a
un respaldo, fuera de la ruta de la petición), una línea de un lote de
calibración o un refit se convierten en una fila de la tabla de Postgres
`decision_jobs`; los workers reclaman los trabajos con `FOR UPDATE SKIP LOCKED`
y un lease de 60 s, reintentan con backoff exponencial hasta 5 intentos y luego
los marcan como `dead`. El worker se ejecuta en línea dentro del proceso de la
API por defecto (`FREEAI_DECISION_WORKER=inline`) o como el proceso
independiente `python -m app.decisions.worker` (`off` en la API). No hace falta
ningún broker externo. Detalles: [DECISIONS.es.md](DECISIONS.es.md#el-worker).

## 3. Flujo de datos: una completion

El camino feliz de `POST /v1/chat/completions` (sin streaming):

```
  client POST                                             HTTP 200
        │                                                     ▲
        ▼                                                     │
  ┌──────────┐   req + session + orch + client                │
  │  main.py │ ─────────────────────────────────────────────┐ │
  │  route   │                                              │ │
  └──────────┘                                              │ │
        │ Orchestrator.chat(req, cfg_repo, rate_repo,       │ │
        │                   usage_repo, strategy_repo, ...) │ │
        ▼                                                    │ │
  ┌──────────────┐                                           │ │
  │ Orchestrator │                                           │ │
  │              │                                           │ │
  │  1. resolve  │ — strategy=auto ? run detect_auto_strategy│ │
  │     strategy │ — else load strategy row (tags)           │ │
  │              │                                           │ │
  │  2. rank     │ — list_providers (enabled + api_key)      │ │
  │              │ — snapshot_all (health+counts+EMA+tokens) │ │
  │              │ — score = DSL + weight + headroom +       │ │
  │              │   latency EMA + reliability - in_flight   │ │
  │              │ — if images: filter to vision providers   │ │
  │              │ — sort desc, preferred gets +100          │ │
  │              │                                           │ │
  │  3. loop     │ — try_reserve (rpm,rpd) via plpgsql       │ │
  │              │   SELECT freeai_try_reserve(name, ...)    │ │
  │              │ — if None → next candidate                │ │
  │              │                                           │ │
  │  4. dispatch │ — provider.complete() with retry-1 on     │ │
  │              │   transient errors                        │ │
  │              │                                           │ │
  │  5. commit   │ — rate_repo.commit (health + counters)    │ │
  │              │ — usage_repo.record (telemetry row)       │ │
  │              │ — prom counters + histograms              │ │
  │              │                                           │ │
  │  6. done     │ — assemble ChatCompletionResponse         │ │
  └──────────────┘                                           │ │
        │                                                    │ │
        ▼                                                    │ │
  get_session() commits the unit-of-work ─────────────────── ┘ │
  (one tx covering rate commit + usage row)                    │
                                                               │
  response returned ─────────────────────────────────────────── ┘
```

### La reserva atómica

La parte menos obvia es el paso 3. El problema que resuelve es que el enfoque
ingenuo de «comprobar capacidad → llamar al proveedor → registrar la llamada»
sufre condiciones de carrera: dos peticiones concurrentes pueden pasar ambas la
comprobación antes de que ninguna incremente el contador.

Un `RLock` de Python cerraría la carrera dentro de un proceso, pero no entre
varios workers. Fontana usa una función plpgsql de Postgres, `freeai_try_reserve`
(consulta [DATABASE.es.md § 3](DATABASE.es.md#3-la-función-de-reserva-atómica)),
que en una sola sentencia:

1. Selecciona (y bloquea) la fila de `provider_stats` con `FOR UPDATE`
2. Comprueba la cuarentena y la salud
3. Cuenta las filas de `rate_events` dentro de las ventanas de rpm/rpd
4. Si se alcanza algún límite, hace `RETURN NULL`
5. Si no, hace `INSERT` de una nueva fila en `rate_events` y devuelve su id

Como todo se ejecuta dentro de una única transacción de Postgres con bloqueos
de fila, dos pods que la llamen a la vez se serializan correctamente. El test
[test_concurrent_reservations_respect_limit](../backend/tests/test_rate_repo.py)
lanza 50 sesiones concurrentes contra un tope de 5 y comprueba que exactamente
5 tienen éxito.

### Ruta de streaming

`/v1/chat/completions` con `stream: true` devuelve un `StreamingResponse` que
itera `orchestrator.stream(...)`. La diferencia clave con la ruta sin streaming
es que el respaldo (fallback) solo funciona **antes de enviar el primer
chunk**: cuando el cliente ya ha empezado a recibir bytes, no podemos cambiar
de proveedor en silencio. Si se produce un error a mitad del stream, lo
relanzamos y terminamos el stream SSE.

El adaptador de streaming de
[openai_compat.py](../backend/app/providers/openai_compat.py) analiza SSE línea
a línea buscando tramas `data: {...}` y emite `StreamChunk`s. Gemini tiene su
propia ruta de streaming porque su API no habla SSE compatible con OpenAI.

## 4. Gestión de errores

### La taxonomía de `ErrorKind`

Todo adaptador de proveedor debe traducir cualquier fallo a un
`ProviderError(kind=ErrorKind.X)`. Después, el orquestador decide qué hacer:

| Kind | Ejemplo | ¿Reintentar en el mismo proveedor? | ¿Pasar al respaldo? | ¿Cuenta como fallo de salud? |
|---|---|---|---|---|
| `AUTH` | 401, 403, falta la clave | no | sí | no, pero pone en cuarentena 24 h (se levanta al actualizar la clave) |
| `RATE_LIMITED` | 429 | no | sí; primero el siguiente **modelo** si el límite es del modelo | no, pone en cuarentena según `Retry-After` o 60 s |
| `QUOTA_EXHAUSTED` | 402, texto sobre créditos, 429 de cuota diaria o mensual | no | sí | no, pone en cuarentena 6 h (402, 429 mensual) / 1 h (429 diario) |
| `MODEL_UNAVAILABLE` | 404, 410, "end of life", `model_not_found`, `decommissioned`, `limit: 0` de Gemini | no | primero el siguiente **modelo** del mismo proveedor, luego el siguiente proveedor | no; el proveedor entra en cuarentena 1 h solo cuando se han agotado todos los modelos del catálogo |
| `CLIENT_ERROR` | otros 400, 422 | no | sí; se detiene cuando 2 proveedores rechazan la petición | no |
| `SERVER_ERROR` | 5xx | sí (configurable, por defecto 1 reintento), salvo un modelo saturado (503, "high demand") si quedan otros modelos | sí; un modelo saturado pasa primero al siguiente **modelo** | sí, suma al circuit breaker |
| `NETWORK` | timeout, conexión reiniciada, stream inactivo | sí (configurable), salvo los timeouts | sí | sí, suma al circuit breaker |
| `PARSING` | forma de respuesta inesperada, 5 o más tramas de stream malformadas | no | sí | sí, suma al circuit breaker |
| `EMPTY_RESPONSE` | 200 OK con `content=""` y sin `tool_calls` | sí | sí | sí, suma al circuit breaker |
| `CONTENT_FILTERED` | `finish_reason="content_filter"`, `SAFETY` de Gemini, etc. | no | sí (salvo que el primer chunk ya se haya enviado a mitad del stream) | **no**: el proveedor está vivo, simplemente rechazó este prompt |
| `DEADLINE` | cortamos al proveedor antes de 30 s para respetar `request_deadline_s` (a partir de 30 s es un timeout `NETWORK`) | no | sí, si queda tiempo | **no**: no dice nada del proveedor |
| `UNKNOWN` | excepción inesperada | no | sí | sí, suma al circuit breaker |

Las reglas viven en `rate_repo.commit()`:
`rate_limited`, `client_error`, `auth`, `quota_exhausted`, `model_unavailable`,
`content_filtered` y `deadline` son **benignos**. Nunca los usamos como prueba de que el
proveedor no está sano, y no cuentan para la racha del circuit breaker.
Los periodos de cuarentena anteriores salen de
`providers.base.quarantine_seconds_for`, que comparten chat, streaming,
embeddings y transcripción.

La rotación de modelos la gestiona el catálogo de proveedores
(`providers/catalog.py`): cada proveedor tiene una cadena ordenada de modelos,
los modelos retirados se omiten, y un modelo que responde `MODEL_UNAVAILABLE`
se recuerda como muerto durante 6 h. Consulta
[providers/CATALOG.es.md](providers/CATALOG.es.md) para ver cómo mantenerlo al
día.

### Límites de peticiones, cuotas y tiempos de enfriamiento de modelos

Los límites se gestionan antes de que cuesten una petición:

- `freeai_try_reserve` aplica `rpm_limit` / `rpd_limit` de forma atómica, y
  `_rank` omite los proveedores que han superado su `tpd_limit`. En los
  proveedores con cuotas por modelo, `tpd_limit` se aplica a cada modelo
  (tokens por modelo en las últimas 24 h, según `usage_events`): se omiten los
  modelos agotados y el proveedor solo se descarta cuando lo está toda su
  cadena.
- Las cabeceras `x-ratelimit-remaining-*` de las respuestas correctas
  (`providers.base.parse_rate_limit_headers`) enfrían un modelo, o la clave
  completa del proveedor, en cuanto el proveedor informa de que se ha agotado.
- En los proveedores cuyas cuotas son por modelo
  (`catalog.quota_scope == "model"`), un 429 o una cuota diaria pasa al
  siguiente modelo del proveedor en lugar de aparcar el proveedor entero. Lo
  mismo ocurre con un 429 de OpenRouter que retransmite la limitación de quien
  aloja el modelo ("Provider returned error").

Todos los enfriamientos viven en `Orchestrator._cooldowns`. Consulta
[providers/CATALOG.es.md](providers/CATALOG.es.md#cómo-se-gestionan-los-límites-de-peticiones-y-las-cuotas).

### Circuit breaker y presupuesto de reintentos

`rate_repo.commit()` implementa un circuit breaker de ventana deslizante por
cada par `(user_id, provider)`. Los parámetros se leen de `app_config` en el
momento de la llamada, de modo que los operadores pueden ajustarlos sin
reiniciar:

| Parámetro | Valor por defecto | Significado |
|---|---|---|
| `circuit_breaker_threshold` | 3 | Fallos no benignos consecutivos que disparan el breaker. |
| `circuit_breaker_window_s` | 300 | Ventana deslizante. Los fallos más antiguos se olvidan: un fallo aislado cada 10 minutos nunca lo dispara. |
| `circuit_breaker_base_cooldown_s` | 30 | Primer enfriamiento tras un disparo. |
| `circuit_breaker_max_cooldown_s` | 3600 | Límite superior. El enfriamiento efectivo es `min(base * 2^cooldown_level, max)`. |
| `provider_max_retries` | 1 | Reintentos por defecto por proveedor ante errores transitorios antes de pasar al respaldo. |
| `user_providers.max_retries` | NULL | Anulación por usuario y proveedor del presupuesto de reintentos. NULL = usar el global. |

`cooldown_level` vive en `provider_stats` y escala en cada disparo sin un éxito
intermedio; un solo éxito lo reinicia. Así tienes un backoff exponencial para un
proveedor realmente roto y una recuperación instantánea cuando vuelve a
funcionar.

### Tokens de salida por minuto

Groq limita algunos modelos por tokens de salida por minuto y solo lo dice en
el propio 429. `output_limits.py` lee de ese error el límite y lo consumido,
cuenta los tokens de las respuestas siguientes y se salta el modelo mientras no
quepa una respuesta de su tamaño habitual. Mientras tanto se usa el siguiente
modelo de la cadena. Un modelo que el cliente pide por su nombre siempre se
intenta. El límite se guarda en memoria 24 h; tras un reinicio, el primer 429
lo vuelve a enseñar.

### Tiempo máximo por petición

Una petición de chat tiene `app_config.request_deadline_s` (90 s por defecto,
`0` = sin límite) para encontrar respuesta, sumando proveedores y reintentos
(`deadline.py`). Mientras queden otros proveedores, el primer modelo de cada uno
puede usar hasta 2/3 del tiempo restante, y sus demás modelos solo se prueban
dentro de la primera mitad. El último proveedor puede usar todo lo que quede. Si
se acaba el tiempo, la petición falla con `ErrorKind.DEADLINE` (504). A un
stream que ya ha empezado a enviar texto no se le aplica, solo el timeout de
inactividad de más abajo.

### Transacciones

`freeai_try_reserve` bloquea la fila de `provider_stats` del proveedor hasta que
termina la transacción, incluso cuando rechaza. Por eso el orquestador, los
embeddings y la transcripción confirman justo después de reservar y después de
registrar cada intento (`rate_repo.end_transaction()`). Nunca llames a un
proveedor con esa transacción abierta: las demás peticiones del usuario a ese
proveedor se quedarían esperando.

### Robustez del streaming

El orquestador envuelve el iterador de chunks del proveedor en
`asyncio.wait_for(anext(it), timeout=stream_idle_timeout_s)` (45 s por
defecto). Si el proveedor se queda en silencio durante más tiempo:

- **Antes de que se haya enviado ningún chunk al cliente**: se lanza como
  `ErrorKind.NETWORK` y se pasa al respaldo con el siguiente proveedor. Lo mismo
  se aplica a cualquier excepción inesperada del adaptador (envuelta como
  `UNKNOWN`), y un `MODEL_UNAVAILABLE` reintenta el stream con el siguiente
  modelo del proveedor. Los chunks sin texto se retienen hasta que llega
  contenido real, así que un stream que termina vacío (un modelo de
  razonamiento que gastó `max_tokens` pensando) se trata como `EMPTY_RESPONSE`
  y también pasa al respaldo.
- **Tras al menos un chunk**: se propaga al cliente como un error SSE; no es
  posible pasar al respaldo una vez que hay bytes en vuelo.

Se toleran hasta 5 tramas SSE malformadas consecutivas antes de rendirse con
`ErrorKind.PARSING`. Una sola trama válida reinicia el contador.

### Limpieza de recursos

Todo endpoint que reserva un hueco de límite de peticiones (`chat`, `stream`,
`/v1/embeddings`, `/v1/audio/transcriptions`) envuelve su sección crítica en un
`try/finally` que:

1. Decrementa el contador de concurrencia en curso (`_in_flight`).
2. Llama a `rate_repo.rollback(reservation)` si el resultado nunca se confirmó,
   lo que evita que los reintentos de clientes cancelados acumulen entradas
   fantasma en `rate_events` que agotarían falsamente el RPM de un proveedor.
3. Cierra el iterador del stream de httpx para que la conexión vuelva al pool.

Esto importa porque los clientes HTTP que agotan el tiempo pronto y reintentan
con insistencia (algunos valores por defecto del SDK de OpenAI) pueden agotar
las reservas más rápido que el tráfico real.

### Mapeo de errores HTTP

El `ProviderError.kind` del orquestador se traduce a un estado HTTP en
[main.py](../backend/app/main.py) mediante `_KIND_TO_STATUS`:

| Kind | HTTP |
|---|---|
| `CLIENT_ERROR` | 400 |
| `RATE_LIMITED`, `QUOTA_EXHAUSTED` | 503 |
| `NETWORK` | 504 |
| cualquier otro | 502 |

El cuerpo es siempre `{detail: {provider, kind, message}}`, de modo que los
clientes pueden reaccionar al `kind` en lugar de analizar cadenas de texto.

## 5. Observabilidad de las peticiones

Cada petición HTTP recibe un `request_id` (de la cabecera `X-Request-Id` si
existe; si no, un hexadecimal nuevo de 16 caracteres). El middleware lo asocia
a los contextvars de `structlog`, de modo que **todas las líneas de log dentro
de esa petición** lo llevan sin que nadie tenga que propagarlo. El mismo id se
devuelve en `X-Request-Id`, así que un cliente que registre un error puede
buscar en los logs del servidor con un solo comando.

Los histogramas de Prometheus viven junto al middleware:

- `freeai_http_requests_total{method,path,status}`
- `freeai_http_request_duration_seconds{method,path}`
- `freeai_provider_calls_total{provider,outcome}` — `outcome` ∈ {success, server_error, rate_limited, auth, network, client_error, parsing, empty_response, content_filtered, model_unavailable, quota_exhausted, unknown}
- `freeai_provider_model_unavailable_total{provider,model}`: si es distinto de cero, el catálogo está desactualizado
- `freeai_provider_call_duration_seconds{provider}`
- `freeai_orchestrator_fallbacks_total{from_provider,to_provider}`
- `freeai_provider_circuit_breaker_trips_total{provider}`: se incrementa cada vez que el breaker se dispara para cualquier usuario de ese proveedor.

Consulta [OPERATIONS.es.md § 3](OPERATIONS.es.md#3-observabilidad) para la
configuración de Grafana.

## 6. Por qué estas decisiones concretas

Decisiones de diseño que conviene tener presentes al hacer evolucionar el
proyecto:

**Postgres como único almacén.** Archivos JSON y contadores en memoria
funcionarían para un solo proceso, pero se vendrían abajo en cuanto ejecutes
`uvicorn --workers 4`. Postgres es lo que hace posibles los despliegues
multi-pod. Se consideró SQLite; la semántica de bloqueo explícito y el
requisito de varios hosts apuntaron a Postgres.

**plpgsql para la función de reserva en lugar de advisory locks + lógica en
Python.** Los advisory locks funcionarían, pero la función mantiene la ruta
caliente íntegramente en SQL: un solo viaje de ida y vuelta por reserva. Un
advisory lock en Python y luego el recuento necesitaría dos viajes, y los dos
tienen que salir bien o los dos mal, lo que supone un riesgo de consistencia
menor pero real.

**DTOs en lugar de devolver filas del ORM desde los repositorios.** El patrón
repositorio a veces se critica por redundante con SQLAlchemy. Lo usamos por una
razón concreta: la vida de la sesión está acotada a una petición HTTP, pero el
código del orquestador y los tests quieren pasar la configuración de los
proveedores sin preocuparse de si la sesión sigue abierta. Los DTOs nos
desacoplan de eso. El coste es una conversión `_row_to_dto`, barata.

**Sin singletons para el orquestador ni los repositorios.** Todo fluye por
`app.state` y `Depends(...)`, sin globales a nivel de módulo. Eso simplifica
los tests: cambias la sesión, no el módulo.

**Frontend en JS puro, sin paso de compilación.** El frontend no necesita
herramientas, ni package.json, ni bundler. Eso mantiene rápido el «clonar →
ejecutar», y la estética de sala de control brutalista es más fácil de mantener
coherente sin las opiniones de una librería de componentes que se te resisten.
Coste: escribimos la manipulación del DOM a mano. A este tamaño (~900 LOC)
compensa.

**`auto_strategy` como heurística, no como llamada a un LLM.** Un clasificador
de intención basado en un LLM sería más preciso, pero añade otra llamada
externa en cada petición. Las heurísticas nos dan el 80 % del beneficio con un
0 % de latencia. El `AutoSignal` se registra en el log para que puedas auditar
las decisiones a posteriori.

## 7. Lo que NO está en la arquitectura

Cosas que todavía no existen, la mayoría a propósito, para que nadie las busque:

- **Sin planificador en segundo plano.** `usage_events.purge_older_than()` y la
  purga de `rate_events` existen como métodos, pero nada los llama todavía. Las
  tablas crecen sin límite hasta que un operador ejecuta la limpieza a mano.
  Consulta [REVIEW.es.md § 2](REVIEW.es.md#2-limitaciones-conocidas).
- **Contadores de límite de peticiones en memoria.** `RateCounterStore` guarda
  las marcas de tiempo de las llamadas por proveedor en un deque para evitar un
  `COUNT(*)` sobre `rate_events` en cada ordenación. La función plpgsql de
  reserva sigue siendo la puerta de corrección. Estos contadores son por pod y
  no se sincronizan entre instancias.
- **EMA de latencia.** `baseline_score()` usa una media móvil exponencial
  (alpha=0.3, guardada en `provider_stats.latency_ema_ms`) en lugar de la
  `last_latency_ms` de una sola muestra. Se calcula de forma atómica en SQL
  para evitar carreras de lectura-escritura.
- **Contador incremental de tokens.** `tokens_today` y `tokens_day_start` en
  `provider_stats` sustituyen al `SUM()` sobre `usage_events` que antes se
  ejecutaba en cada petición. También se calcula de forma atómica en SQL.
- **Puntuación consciente de la concurrencia.** El orquestador lleva la cuenta
  de las peticiones en curso por proveedor y penaliza a los proveedores
  ocupados en la fórmula de puntuación.
- **Enrutado de visión.** Las peticiones con bloques de contenido `image_url` se
  filtran automáticamente hacia los proveedores con capacidad de visión (Gemini,
  OpenRouter). Los proveedores sin visión se excluyen del conjunto de
  candidatos.
- **Sin multi-tenencia.** Una instalación es un único «tenant» lógico (usuario).
  Las claves de cliente limitan el acceso, pero no separan los datos por
  espacios de nombres.
- **Sin seguimiento de costes.** Contamos tokens, pero no los traducimos a
  dólares.
- **Sin enrutado a nivel de modelo.** El orquestador elige un proveedor, nunca
  un modelo concreto dentro de un proveedor. Las etiquetas de estrategia viven
  en la fila del proveedor.
- **Sin más de 1 reintento por proveedor.** `_MAX_RETRIES = 1`. Los fallos
  transitorios tienen una segunda oportunidad; después, respaldo.
- **Sin particionado de las tablas de eventos.** Son tablas heap normales con
  índices. El particionado por tiempo empieza a ser interesante hacia los ~10M
  de filas.
