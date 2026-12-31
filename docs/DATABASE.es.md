[English](DATABASE.md) | Español

# Esquema de la base de datos

> Postgres 14+. El esquema lo gestiona Alembic en
> [backend/alembic/versions/](../backend/alembic/versions/). `FREEAI_AUTO_MIGRATE=true`
> (el valor por defecto) ejecuta `alembic upgrade head` al arrancar.

## 1. Tablas (13 básicas + tablas de decisiones)

```
┌──────────────┐         ┌──────────────────┐         ┌──────────────┐
│  app_config  │         │    strategies    │         │ model_prices │
│  (singleton) │         │                  │         │              │
└──────────────┘         └──────────────────┘         └──────────────┘

┌─────────┐ 1 :: N ┌─────────────────┐ 1 :: N ┌──────────────────┐
│  users  │────────│ user_providers  │────────│  provider_stats  │
│         │        │ (per-user keys) │        │  (per-user)      │
└─────────┘        └─────────────────┘        └──────────────────┘
    │ 1                   │ N (provider_name FK)
    │                     ▼
    │ N           ┌──────────────┐ 1 :: N ┌──────────────┐
    ▼             │  providers   │────────│ rate_events  │
┌────────────────┐│  (catalog)   │        └──────────────┘
│ refresh_tokens │└──────────────┘
└────────────────┘

┌──────────┐ 1 :: N ┌────────────────────┐
│ clients  │────────│ client_rate_events │
└──────────┘        └────────────────────┘

┌──────────────────┐         ┌──────────────────────┐
│   usage_events   │ rolled  │  usage_daily_rollup  │
│ (90d retention)  │ ──────▶ │  (730d retention)    │
└──────────────────┘         └──────────────────────┘
(no FKs on usage_events — client_hash + provider_name are loose references
so retention is independent from the catalog rows.)
```

### `app_config`: singleton

| Columna | Tipo | Notas |
|---|---|---|
| `id` | int PK | Siempre 1. Una sola fila. |
| `default_strategy` | `varchar(32)` | Nombre de la estrategia por defecto (coincide con `strategies.name`). |
| `enable_fallback` | bool | Interruptor global de apagado de la cadena de respaldo (fallback). |
| `admin_token_hash` | text nullable | SHA-256 del token de administrador (migración 0005). |
| `provider_max_retries` | int | Presupuesto de reintentos por defecto por proveedor ante errores transitorios. Se puede sobrescribir por usuario y proveedor con `user_providers.max_retries`. Por defecto `1`. (migración 0018) |
| `stream_idle_timeout_s` | float | Segundos sin recibir un fragmento antes de que el orquestador considere bloqueado un upstream en streaming. Por defecto `45.0`. (migración 0018) |
| `request_deadline_s` | float | Segundos que una petición de chat puede pasar buscando respuesta, sumando todos los proveedores. `0` = sin límite. Por defecto `90.0`. (migración 0026) |
| `circuit_breaker_threshold` | int | Fallos consecutivos no benignos que disparan el cortacircuitos. Por defecto `3`. (migración 0019) |
| `circuit_breaker_window_s` | int | Ventana deslizante de la racha; los fallos más antiguos se olvidan. Por defecto `300`. (migración 0019) |
| `circuit_breaker_base_cooldown_s` | int | Primer enfriamiento tras dispararse. Por defecto `30`. (migración 0019) |
| `circuit_breaker_max_cooldown_s` | int | Límite superior. El enfriamiento efectivo es `min(base * 2^level, max)`. Por defecto `3600`. (migración 0019) |
| `catalog_version` | `varchar(32)` nullable | Último `CATALOG_VERSION` que `ConfigRepository.sync_catalog()` volcó en `providers` / `model_prices`. Si no coincide al arrancar, se vuelve a sincronizar. (migración 0021) |
| `updated_at` | float (epoch) | |

Esto existe como tabla y no como variable de entorno porque la estrategia, el
respaldo y los parámetros de robustez se cambian desde la interfaz (o desde una
futura API de administración) en tiempo de ejecución, y las variables de entorno
exigen reiniciar.

### `providers`: configuración de proveedores

| Columna | Tipo | Notas |
|---|---|---|
| `name` | `varchar(64)` PK | Coincide con una clave de `PROVIDER_REGISTRY`. Añadir una fila con un nombre que no esté en el registro es inofensivo (se filtrará al ordenar). |
| `enabled` | bool | Si es false, nunca se considera para el enrutado. |
| `api_key_encrypted` | text | Cifrada con Fernet mediante `app.crypto`. Las claves en claro nunca tocan el disco. |
| `rpm_limit` | int nullable | Tope por minuto. NULL = sin límite. |
| `rpd_limit` | int nullable | Tope por día. NULL = sin límite. |
| `weight` | float | Preferencia ajustable por el operador. Mayor = se elige antes en caso de empate. |
| `tags` | `text[]` | Etiquetas de capacidades (`fast`, `coding`, `vision`…). Las estrategias puntúan a los proveedores según coincidan con ellas. |
| `default_model` | `varchar(256)` nullable | Se usa cuando una petición no especifica `model`. |
| `updated_at` | float | |

Se rellena a partir de
[config_repo.DEFAULT_PROVIDERS](../backend/app/repositories/config_repo.py) la
primera vez que se ejecuta `seed_defaults_if_empty()`, que se invoca desde
`lifespan`.

### `provider_stats`: salud y cuarentena

Estado por usuario y proveedor (PK compuesta `(user_id, provider_name)` desde
que la migración 0014 añadió el aislamiento multiusuario).

| Columna | Tipo | Notas |
|---|---|---|
| `user_id` | int PK (parte 1) | Añadida por la migración 0014 para aislar la salud y la cuarentena por usuario. |
| `provider_name` | `varchar(64)` PK (parte 2), FK providers(name) CASCADE | |
| `healthy` | bool | Pasa a false cuando se dispara el cortacircuitos. |
| `consecutive_failures` | int | Contador de la racha; se reinicia tras un éxito. También se pone a 0 cuando el cortacircuitos se dispara de verdad, para que el siguiente fallo abra una ventana nueva. |
| `recent_failures_started_at` | float | Marca de tiempo epoch del primer fallo de la racha actual. Si `now - this > circuit_breaker_window_s`, la racha se reinicia antes de contar un fallo nuevo. (migración 0019) |
| `cooldown_level` | smallint | Cuántas veces se ha disparado el cortacircuitos sin una llamada correcta entre medias. El enfriamiento es `min(base * 2^level, max)`. Vuelve a 0 con cualquier éxito. (migración 0019) |
| `quarantined_until` | float | Marca de tiempo epoch. 0 = no está en cuarentena. `try_reserve` rechaza reservas mientras `quarantined_until > now`. |
| `last_error` | text | Último mensaje de error legible por personas |
| `last_error_kind` | `varchar(32)` | `ErrorKind.value` del último fallo |
| `last_latency_ms` | int | La llamada observada más reciente |
| `latency_ema_ms` | float | Media móvil exponencial (alpha=0.3). Se calcula de forma atómica en SQL en cada éxito. Lo usa `baseline_score()` para una puntuación de latencia estable. (migración 0011) |
| `total_calls`, `total_failures` | int | Contadores acumulados: se usan en los paneles y en la penalización por fiabilidad |
| `tokens_today` | bigint | Contador incremental de tokens. Se actualiza de forma atómica en SQL en cada éxito. Sustituye a la consulta `SUM()` que se ejecutaba sobre `usage_events` en cada ordenación. (migración 0011) |
| `tokens_day_start` | float | Marca de tiempo epoch del día del contador actual. Cuando `now - day_start >= 86400`, el contador se reinicia. (migración 0011) |
| `updated_at` | float | |

Esta fila se crea de forma perezosa con `freeai_try_reserve` la primera vez que
se usa un proveedor. Es una tabla aparte de `providers` porque se modifica en
cada petición: mantenerla separada evita la contención a nivel de fila sobre la
fila de configuración y permite que los operadores editen la configuración de un
proveedor sin bloquear la ruta caliente.

**Los tipos de error benignos** (`rate_limited`, `client_error`, `auth`,
`quota_exhausted`, `model_unavailable`, `content_filtered`,
`deadline`) actualizan
`last_error*` pero **no** incrementan `consecutive_failures`: no son fallos de
salud del proveedor, sino rechazos propios de la petición. Consulta
[rate_repo.py:`_BENIGN_ERRORS`](../backend/app/repositories/rate_repo.py).

### `rate_events`: registro de reservas

| Columna | Tipo | Notas |
|---|---|---|
| `id` | int PK autoincrement | |
| `provider_name` | `varchar(64)`, FK providers(name) CASCADE, indexada | |
| `occurred_at` | float indexada | Marca de tiempo epoch de la reserva |

El índice `ix_rate_events_provider_time` sobre `(provider_name, occurred_at)`
hace que el recuento de la ventana deslizante sea un barrido por rango.

**Importante**: esta tabla es **solo de adición para el límite de peticiones**.
El orquestador reserva un hueco insertando una fila y después la conserva
(llamada correcta) o la borra (rollback). La tabla no tiene política de
retención: las filas de más de un día no aportan nada a ningún recuento, pero
nada las elimina. Consulta [REVIEW.es.md § 2](REVIEW.es.md#2-limitaciones-conocidas).

### `clients`: claves de API entrantes

| Columna | Tipo | Notas |
|---|---|---|
| `key_hash` | `varchar(64)` PK | SHA-256 de la clave en claro. La clave en claro nunca se guarda. |
| `name` | `varchar(128)` | Etiqueta legible, se muestra en el panel de administración |
| `rpm_limit` | int | Tope de peticiones por cliente |
| `enabled` | bool | Interruptor de apagado suave (revocar suele borrar) |
| `created_at` | float | |

### `usage_events`: telemetría, fuente de las analíticas

| Columna | Tipo | Notas |
|---|---|---|
| `id` | bigint PK autoincrement | `BigInteger` porque es la tabla que más crece |
| `occurred_at` | float indexada | |
| `provider_name` | `varchar(64)` indexada | Sin FK: la retención es independiente de la fila del proveedor |
| `model` | `varchar(256)` nullable | Se rellena en caso de éxito, NULL en caso de fallo |
| `strategy` | `varchar(32)` | Lo que el orquestador usó realmente |
| `outcome` | `varchar(32)` | `success` o un `ErrorKind.value` |
| `latency_ms` | int | Tiempo real de reloj de ese único intento con un proveedor |
| `prompt_tokens`, `completion_tokens` | int | 0 en streaming (los proveedores no informan de tokens en SSE) |
| `fallback_position` | int | 1 = primer intento, 2 = tras un respaldo, etc. |
| `client_hash` | `varchar(64)` nullable | Qué cliente hizo la llamada (en modo bootstrap, NULL) |
| `cost_usd` | float nullable | Coste congelado en el momento de la escritura para que cambios futuros de precio no reescriban el historial. `NULL` = sin precio registrado al facturar; `0` = capa gratuita explícita / ruta `:free`. (migración 0020) |

Dos índices: `ix_usage_events_time` sobre `occurred_at` y
`ix_usage_events_provider_time` sobre `(provider_name, occurred_at)`. Dan
servicio a las consultas de agregación de
[usage_repo.summary()](../backend/app/repositories/usage_repo.py).

### `users`: cuentas registradas (migración 0012)

| Columna | Tipo | Notas |
|---|---|---|
| `id` | int PK autoincrement | |
| `username` | `varchar(64)` único | Nombre de inicio de sesión |
| `password_hash` | text | bcrypt |
| `role` | `varchar(16)` | `admin` o `user` |
| `max_clients` | int | Tope de clientes de API que puede tener este usuario. Por defecto 5. |
| `created_at`, `updated_at` | float | |

Se crea vacía; el primer administrador se crea con el asistente de configuración
o con la CLI migrate-token.

### `refresh_tokens`: refresco de JWT (migración 0012)

| Columna | Tipo | Notas |
|---|---|---|
| `id` | int PK autoincrement | |
| `user_id` | int FK users(id) CASCADE | |
| `token_hash` | `varchar(64)` único | SHA-256 del token de refresco en claro |
| `expires_at` | float | Marca de tiempo epoch |
| `created_at` | float | |

Los tokens en claro se entregan al cliente una sola vez al iniciar sesión y no
se pueden volver a derivar.

### `user_providers`: credenciales por usuario (migración 0013)

Sobrescrituras por usuario de la configuración de proveedores. La tabla global
`providers` pasó a ser un catálogo sin claves; las credenciales reales viven
aquí.

| Columna | Tipo | Notas |
|---|---|---|
| `id` | int PK autoincrement | |
| `user_id` | int FK users(id) CASCADE, indexada | |
| `provider_name` | `varchar(64)` FK providers(name) CASCADE | |
| `api_key_encrypted` | text nullable | Cifrada con Fernet |
| `enabled` | bool | Interruptor de apagado por usuario |
| `rpm_limit`, `rpd_limit`, `tpd_limit` | int nullable | Sobrescrituras por usuario. NULL = usar el valor por defecto del catálogo. |
| `weight` | float nullable | |
| `default_model` | `varchar(256)` nullable | |
| `max_retries` | int nullable | Sobrescritura por usuario de `app_config.provider_max_retries`. NULL = usar la global. (migración 0018) |
| `created_at`, `updated_at` | float | |
| `UNIQUE(user_id, provider_name)` | | |

### `client_rate_events`: registro del límite de peticiones entrantes (migración 0004)

| Columna | Tipo | Notas |
|---|---|---|
| `id` | bigint PK autoincrement | |
| `client_hash` | `varchar(64)` indexada | |
| `occurred_at` | float | |

Sin FK sobre `client_hash`: los clientes revocados pueden conservar eventos
hasta que se ejecute el trabajo de purga. Lo consume la función plpgsql
`freeai_try_reserve_client`.

### `usage_daily_rollup`: analíticas de larga retención (migración 0017)

Resúmenes diarios preagregados de `usage_events`, con clave
`(user_id, day, provider_name, model, strategy)`. Conserva 730 días para que el
panel de analíticas pueda hacer consultas interanuales sin recorrer la tabla de
eventos en bruto (que rota a los 90 días).

| Columna | Tipo | Notas |
|---|---|---|
| `user_id`, `day`, `provider_name`, `model`, `strategy` | PK compuesta | |
| `total_calls`, `success_calls`, `failed_calls` | bigint | |
| `sum_latency_ms` | bigint | Para calcular la media. |
| `p50_latency_ms`, `p95_latency_ms`, `p99_latency_ms` | int | |
| `avg_ttfb_ms` | int | |
| `prompt_tokens`, `completion_tokens` | bigint | |
| `sum_cost_usd` | float | Suma de `usage_events.cost_usd` del día. Permite que la vista de analíticas de ventana larga (≥30d) lleve el coste junto a los tokens sin recorrer los eventos en bruto. (migración 0020) |
| `errors_by_kind` | JSONB | Mapa de `ErrorKind → recuento` de ese día. |
| `fallback_position_hist` | JSONB | Histograma de cuántas veces se usó cada posición de respaldo. |
| `updated_at` | float | |

Se rellena cada hora con la tarea en segundo plano `rollup_daily` (consulta el
lifespan de `main.py`).

### `strategies`: reglas de enrutado como datos

| Columna | Tipo | Notas |
|---|---|---|
| `name` | `varchar(32)` PK | Coincide con el campo `strategy` de las peticiones |
| `tags` | `text[]` | Lista ordenada: la primera etiqueta es la de más peso en la puntuación |
| `description` | text | Se muestra en la interfaz |
| `is_builtin` | bool | Las integradas se pueden editar pero no borrar |
| `updated_at` | float | |

Se rellena a partir de
[strategy_repo.BUILTIN_STRATEGIES](../backend/app/repositories/strategy_repo.py)
la primera vez que se ejecuta `seed_builtins_if_missing()`.

### `model_prices`: coste unitario por modelo (migración 0020)

| Columna | Tipo | Notas |
|---|---|---|
| `provider_name` | `varchar(64)` PK (parte 1) | Coincide con `providers.name`. Sin FK: los administradores pueden cargar precios de modelos de proveedores que aún no están habilitados. |
| `model` | `varchar(256)` PK (parte 2) | El identificador del modelo tal como aparece en `usage_events.model`. |
| `input_price_per_million_usd` | float | Precio por millón de tokens de prompt. Por millón es la unidad estándar del sector y evita los líos de precisión de `Numeric`. |
| `output_price_per_million_usd` | float | Lo mismo para los tokens de respuesta. |
| `currency` | `varchar(8)` | Hoy siempre `"USD"`; la columna existe para que un futuro modo multidivisa no necesite una migración. |
| `updated_at` | float | |

Se rellena con las listas de precios públicas de `KNOWN_MODELS` a fecha de
2026-05. Las filas se insertan con `ON CONFLICT DO NOTHING`, así que los precios
ajustados por un administrador sobreviven a una nueva ejecución de la migración.
Los SKU de capa gratuita y las rutas `:free` de OpenRouter se insertan como
`0.0/0.0`. Se mantiene mediante los endpoints `/api/pricing/*`.

## 2. Migraciones

Alembic se configura en [alembic.ini](../backend/alembic.ini); el archivo de
entorno está en [alembic/env.py](../backend/alembic/env.py). La URL de la base de
datos sale de `FREEAI_DATABASE_URL` en tiempo de ejecución: `env.py` la lee con
`get_settings()`, así que nunca necesitas ponerla en `alembic.ini`.

### Revisiones actuales

```
0001 — initial schema: app_config, providers, provider_stats, rate_events,
       clients, plus the freeai_try_reserve plpgsql function.
0002 — adds usage_events and strategies.
0003 — fix quarantine heal logic.
0004 — client_rate_events table + freeai_try_reserve_client plpgsql.
0005 — admin_token_hash column on app_config.
0006 — ttfb_ms column on usage_events + bigint IDs.
0007 — fix reserve race condition in plpgsql.
0008 — strategy DSL: definition JSONB column, drops tags.
0009 — rename latency_p50_ms to last_latency_ms.
0010 — tpd_limit column on providers.
0011 — scoring optimizations: latency_ema_ms, tokens_today, tokens_day_start
       on provider_stats.
0012 — users + refresh_tokens tables; JWT auth.
0013 — user_providers table; per-user credentials. Existing provider keys
       migrate to user_id=1 (placeholder admin).
0014 — multi-user scoping: composite PK (user_id, provider_name) on
       provider_stats + rate_events.user_id.
0015 — backfill user_id on legacy usage_events.
0016 — data-only fix for orphaned provider keys from 0013.
0017 — usage_daily_rollup table for long-retention analytics.
0018 — app_config.provider_max_retries (default 1),
       app_config.stream_idle_timeout_s (default 45.0),
       user_providers.max_retries (nullable per-user override).
0019 — app_config.circuit_breaker_threshold / window_s /
       base_cooldown_s / max_cooldown_s, plus
       provider_stats.recent_failures_started_at and
       provider_stats.cooldown_level for exponential backoff.
0020 — model_prices table for cost tracking; usage_events.cost_usd
       (frozen at write time); usage_daily_rollup.sum_cost_usd.
0021 — app_config.catalog_version: last provider catalog applied by
       sync_catalog() at startup (see docs/providers/CATALOG.md).
0022 — response_store: /v1/responses history (previous_response_id) and
       items (item_reference), per user, 24 h TTL, purged hourly.
0023 — decision providers: rate_events.kind and rate_events.shadow;
       provider_stats.kind (part of the primary key); usage_events.budget_units;
       user_providers.extra_encrypted (e.g. Cloudflare account_id);
       table provider_budget_usage (Neurons per UTC day); SQL functions
       freeai_try_reserve (now with p_kind), freeai_try_reserve_shadow and
       freeai_try_reserve_budget.
0024 — decision_settings, decision_questions, decision_samples,
       decision_batches, decision_jobs (index ix_decision_jobs_status_run and
       the unique partial index uq_decision_jobs_dedupe).
0025 — decision_maps (unique per pair + version) and decision_approvals
       (state CHECK approved / suspended / revoked).
0026 — app_config.request_deadline_s (default 90.0; 0 = no limit).
```

### Tablas de decisiones (0023-0025)

Todas son por usuario y se describen funcionalmente en
[DECISIONS.es.md](DECISIONS.es.md).

| Tabla | Finalidad |
|---|---|
| `decision_settings` | Una fila por usuario: cadena (JSON), tasas y topes de la sombra, umbrales de aprobación, `max_agreement_drop`, `paid_calibration_cap_usd`. |
| `decision_questions` | Una fila por huella de pregunta: instrucciones y criterios canónicos, puntos de corte, número de peticiones, `superseded_by`. |
| `decision_samples` | Respuestas emparejadas (principal frente a respaldo) usadas para ajustar los mapas. Se conservan las últimas 5.000 por par; el 20 % es holdout. |
| `decision_maps` | Mapas isotónicos ajustados (nudos y métricas), versionados por (usuario, huella, referencia, candidato). |
| `decision_approvals` | Aprobación vigente de un par: `approved`, `suspended` o `revoked`, con la versión, el motivo y quién la fijó (`system` cuando se suspende automáticamente). |
| `decision_batches` | Lotes de calibración subidos como JSONL. |
| `decision_jobs` | La cola de trabajos: `kind` (`shadow`, `batch_item`, `refit`), `status` (`queued`, `running`, `done`, `dead`), intentos, lease, `run_after`, clave de deduplicación y una carga que se borra al cerrarse el trabajo. Los trabajos cerrados de más de 7 días se purgan cada hora. |
| `provider_budget_usage` | Por usuario, proveedor y día UTC: unidades de presupuesto consumidas (Neurons de Cloudflare), separadas en reales y de sombra. |

### Ejecutar las migraciones

Automático (por defecto):

```bash
FREEAI_AUTO_MIGRATE=true python run.py
```

Manual:

```bash
cd backend
alembic upgrade head       # apply all pending
alembic current            # show current revision
alembic history            # list revisions
alembic downgrade -1       # back up one
```

### Crear una migración nueva

```bash
cd backend
alembic revision -m "add indexes on foo"
```

Después edita el archivo generado en `alembic/versions/`. La autogeneración
(`--autogenerate`) *funciona*, pero revisa el resultado: no siempre detecta las
particularidades de Postgres (la función `freeai_try_reserve`, los valores por
defecto de arrays, los valores por defecto del servidor con
`EXTRACT(EPOCH FROM NOW())`).

**No edites migraciones existentes** una vez aplicadas en cualquier sitio. Crea
una nueva que corrija la anterior.

## 3. La función de reserva atómica

`freeai_try_reserve` vive en la migración 0001. Es la razón por la que Fontana es
seguro bajo concurrencia: la función comprueba e inserta de forma atómica dentro
de una única sentencia de Postgres, con bloqueos de fila.

```sql
CREATE OR REPLACE FUNCTION freeai_try_reserve(
    p_name TEXT,
    p_rpm INTEGER,
    p_rpd INTEGER
) RETURNS BIGINT AS $$
DECLARE
    v_now DOUBLE PRECISION := EXTRACT(EPOCH FROM NOW());
    v_minute_count INTEGER;
    v_day_count INTEGER;
    v_id BIGINT;
    v_quarantined DOUBLE PRECISION;
    v_healthy BOOLEAN;
BEGIN
    -- Lock the stats row if it exists; create it otherwise
    SELECT quarantined_until, healthy INTO v_quarantined, v_healthy
    FROM provider_stats WHERE provider_name = p_name FOR UPDATE;
    IF NOT FOUND THEN
        INSERT INTO provider_stats (provider_name) VALUES (p_name)
        ON CONFLICT (provider_name) DO NOTHING;
        v_quarantined := 0;
        v_healthy := TRUE;
    END IF;

    IF v_quarantined > v_now THEN
        RETURN NULL;
    END IF;
    IF NOT v_healthy AND v_quarantined = 0 THEN
        RETURN NULL;
    END IF;

    -- Sliding window counts
    IF p_rpm IS NOT NULL THEN
        SELECT COUNT(*) INTO v_minute_count FROM rate_events
            WHERE provider_name = p_name AND occurred_at >= v_now - 60;
        IF v_minute_count >= p_rpm THEN
            RETURN NULL;
        END IF;
    END IF;
    IF p_rpd IS NOT NULL THEN
        SELECT COUNT(*) INTO v_day_count FROM rate_events
            WHERE provider_name = p_name AND occurred_at >= v_now - 86400;
        IF v_day_count >= p_rpd THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO rate_events (provider_name, occurred_at) VALUES (p_name, v_now)
    RETURNING id INTO v_id;
    RETURN v_id;
END;
$$ LANGUAGE plpgsql;
```

### Garantía de concurrencia

Como todo ocurre dentro de una única sentencia `SELECT freeai_try_reserve(...)`,
se ejecuta en una sola transacción de Postgres. El `FOR UPDATE` sobre
`provider_stats` serializa a dos reservadores concurrentes del mismo proveedor:
el que ejecute primero el SELECT retiene la fila y el segundo se bloquea, de
modo que cuando hace su recuento de ventana ya ve la inserción del primero. El
efecto neto es que los contadores por minuto y por día nunca se cuentan mal bajo
contención.

La prueba
[test_concurrent_reservations_respect_limit](../backend/tests/test_rate_repo.py)
lo verifica: 50 sesiones concurrentes contra un tope de 5 → tienen éxito
exactamente 5.

### Problemas conocidos de la función

Se tratan en detalle en [REVIEW.es.md](REVIEW.es.md); se listan aquí porque
afectan directamente a este esquema:

1. **`IF NOT v_healthy AND v_quarantined = 0 THEN RETURN NULL`** (línea 113 de
   0001) bloquea de forma permanente a cualquier proveedor cuya cuarentena haya
   expirado pero cuyo indicador `healthy` aún no se haya restablecido. Habría que
   quitarlo: la columna de cuarentena es la fuente de autoridad.
2. **Violación de FK en el límite de peticiones por cliente.**
   `security._try_acquire_client_slot` llama a
   `freeai_try_reserve('client:xxxx', rpm, NULL)` con un nombre de proveedor
   sintético que no existe en la tabla `providers`. Tanto el `INSERT INTO
   provider_stats` inicial (FK `providers.name`) como el `INSERT INTO
   rate_events` (la misma FK) violan la clave foránea. **El límite de peticiones
   por cliente no funciona hoy**: falla en la primera llamada real de un
   cliente. El modo bootstrap nunca lo dispara, por eso nadie lo ha notado.
3. **`hash()` no determinista en la clave del bloqueo advisory** para los
   límites de peticiones de cliente ([security.py:89](../backend/app/security.py)).
   El `hash()` de Python se salpimenta por proceso desde la versión 3.3, así que
   la clave del bloqueo difiere entre pods y se pierde el sentido.

## 4. Patrones de acceso

Lo que los repositorios hacen realmente contra el esquema. Útil para razonar
sobre índices o al añadir consultas.

### ConfigRepository ([config_repo.py](../backend/app/repositories/config_repo.py))

- `list_providers()`: `SELECT * FROM providers ORDER BY name`. Se llama en cada
  `/v1/chat/completions` y en `/api/providers`. O(N), con N = número de
  proveedores, normalmente de 6 a 10.
- `get_provider(name)`: búsqueda por PK.
- `upsert_provider(dto)`: `INSERT ... ON CONFLICT (name) DO UPDATE`.
- `seed_defaults_if_empty()`: una sola vez al arrancar.

### RateRepository ([rate_repo.py](../backend/app/repositories/rate_repo.py))

- `try_reserve(...)`: la función plpgsql de arriba.
- `commit(...)`: `UPDATE provider_stats`. Con errores benignos actualiza los
  metadatos y la cuarentena; con fallos de racha, incrementa el contador y fija
  la cuarentena.
- `snapshot(name)`: dos sentencias: un recuento de ventana sobre `rate_events` y
  una búsqueda por PK en `provider_stats`. Se usa al ordenar, así que **se llama
  una vez por candidato y petición**. Con 6 proveedores → 6×2 = 12 consultas por
  petición. Primera optimización si la ordenación se convierte en un punto
  caliente: agrupar en un `SELECT ... FROM rate_events GROUP BY provider_name`
  más un `SELECT * FROM provider_stats`.
- `reset_health(name)`: `UPDATE provider_stats SET ...`.
- `purge_old_events(seconds)`: `DELETE` de lo anterior al umbral. **Todavía no
  se llama desde ningún sitio.**

### UsageRepository ([usage_repo.py](../backend/app/repositories/usage_repo.py))

- `record(event)`: `session.add(row)`, con flush al confirmar la sesión. Un
  INSERT por envío. Con respaldo, dos o más INSERT por petición.
- `summary(window, buckets)`: cuatro SELECT sobre `usage_events`:
  - totales + percentiles (`PERCENTILE_CONT` para p50/p95)
  - by_provider (`GROUP BY provider_name`)
  - by_strategy (`GROUP BY strategy`)
  - by_outcome (`GROUP BY outcome`) + la serie de cubos de tiempo
    (`FLOOR((occurred_at - :since) / :width)`)
  Todos filtrados por `occurred_at >= :since`, que atiende el índice
  `ix_usage_events_time`.

### ClientRepository ([client_repo.py](../backend/app/repositories/client_repo.py))

- `find_by_raw_key(raw)`: calcula el hash y luego busca por PK.
- `has_any()`: `SELECT key_hash LIMIT 1`. Se llama en cada petición `/v1/*` en
  `require_client` para decidir el modo bootstrap. Una caché de una fila sería
  una optimización barata.

### StrategyRepository ([strategy_repo.py](../backend/app/repositories/strategy_repo.py))

- `list_all()`, `get(name)`: `SELECT * FROM strategies`, búsqueda por PK.
- `upsert`, `delete`: directos.
- Una caché TTL en proceso va por delante de `.get(name)` para que
  `_resolve_strategy` no consulte la base de datos en cada chat completion.

## 5. Copias de seguridad

Como mínimo, haz copia de las tablas de configuración: `users`,
`refresh_tokens`, `user_providers`, `providers`, `clients`, `strategies`,
`app_config` y `model_prices`. Perderlas te cuesta las cuentas, las claves de
proveedor cifradas y los precios, y nada de eso se puede regenerar. Las tablas
de eventos (`rate_events`, `usage_events`, `provider_stats`,
`client_rate_events`, `usage_daily_rollup`) sí son regenerables; perderlas te
cuesta el historial de analíticas y una breve ventana en la que los proveedores
parecen "fríos".

```bash
pg_dump -U freeai -d freeai \
  --table=users --table=refresh_tokens --table=user_providers \
  --table=providers --table=clients --table=strategies \
  --table=app_config --table=model_prices \
  --data-only --format=custom \
  -f freeai-config-$(date +%F).dump
```

> Las claves de proveedor de `user_providers.api_key_encrypted` están cifradas
> con Fernet usando la clave maestra de `backend/data/.master_key`. **Haz copia
> también de ese archivo**: sin él, el volcado anterior no sirve al restaurar.

Consulta [OPERATIONS.es.md § 4](OPERATIONS.es.md#4-copia-de-seguridad-y-restauración) para el
procedimiento completo de copias de seguridad.

## 6. Conectarse para consultas puntuales

```bash
# docker compose (recomendado: Postgres no expone puerto en el host por defecto)
docker compose exec postgres psql -U freeai -d freeai

# Solo si mapeas un puerto en docker-compose.override.yml, p. ej. 15432:
# psql "postgresql://freeai:freeai@localhost:15432/freeai"
```

Consultas útiles:

```sql
-- What's the success rate per provider in the last hour?
SELECT provider_name,
       COUNT(*) AS calls,
       COUNT(*) FILTER (WHERE outcome = 'success') AS success,
       ROUND(100.0 * COUNT(*) FILTER (WHERE outcome = 'success') / COUNT(*), 1) AS pct
FROM usage_events
WHERE occurred_at >= EXTRACT(EPOCH FROM NOW()) - 3600
GROUP BY provider_name
ORDER BY calls DESC;

-- Who's in quarantine right now?
SELECT provider_name, healthy, quarantined_until, last_error_kind, last_error
FROM provider_stats
WHERE NOT healthy OR quarantined_until > EXTRACT(EPOCH FROM NOW());

-- Current rpm/rpd for every provider
SELECT provider_name,
       COUNT(*) FILTER (WHERE occurred_at >= EXTRACT(EPOCH FROM NOW()) - 60)    AS rpm,
       COUNT(*) FILTER (WHERE occurred_at >= EXTRACT(EPOCH FROM NOW()) - 86400) AS rpd
FROM rate_events
GROUP BY provider_name;

-- Fallback rate (how often the first choice fails)
SELECT
  ROUND(100.0 * COUNT(*) FILTER (WHERE fallback_position > 1) / NULLIF(COUNT(*), 0), 2) AS fallback_pct
FROM usage_events
WHERE occurred_at >= EXTRACT(EPOCH FROM NOW()) - 86400;
```
