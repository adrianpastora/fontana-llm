[English](OPERATIONS.md) | Español

# Operaciones

> Cómo ejecutar, observar, respaldar y recuperar Fontana en producción.

## 1. Modos de despliegue

### 1.1 Docker Compose: mínimo

```bash
docker compose up --build
```

Dos contenedores:

- `postgres:16-alpine`: volumen `freeai_pg` persistido en el host
- `freeai`: construido a partir de [backend/Dockerfile](../backend/Dockerfile),
  ejecuta `uvicorn --workers 2` y comprueba su salud contra `/api/health`

Puertos expuestos en el host: **`8000`** (freeai) y **`127.0.0.1:5444`**
(postgres). Postgres está enlazado a la interfaz de loopback para que nunca se
filtre a una red pública: conéctate desde el host con `docker compose exec
postgres psql -U freeai -d freeai` o apuntando un cliente local a
`127.0.0.1:5444`.

**Primera ejecución (modo por defecto)**: abre la interfaz web. La primera
petición aterriza en un formulario **Create admin**: usuario + contraseña +
confirmación de contraseña. La clave maestra de cifrado se genera
automáticamente y se activa en silencio durante el lifespan; el frontend
obtiene el token de bootstrap de `GET /api/setup/bootstrap-token` (solo para
peers de loopback) y lo envía en la cabecera `X-Bootstrap-Token`, sin que el
operador tenga que copiar nada a mano.

**Primera ejecución (modo paranoico)**: define
`FREEAI_REQUIRE_BOOTSTRAP_HEADER=true` cuando la primera petición a tu
instancia pueda venir de cualquier punto de internet (es raro; normalmente tu
proxy inverso ya está en marcha antes de que lleguen los clientes). En modo
paranoico:
  - La clave maestra se imprime una vez en stdout y **debe** pegarse en el
    formulario de configuración antes de pasar a `data/.master_key`.
  - El token de bootstrap también se imprime en stdout y el endpoint de
    loopback responde con 403, así que el operador también debe pegarlo en el
    formulario.
  - El frontend muestra ambos campos automáticamente cuando
    `GET /api/setup/status` informa `paranoid_mode: true`.

**Primera ejecución (asistente heredado con token de administración)**: define
`FREEAI_LEGACY_INITIAL_SETUP=true` para reactivar el flujo antiguo, que pide un
único token de administración con hash bcrypt y, opcionalmente, claves de
proveedor. Es útil para instalaciones que migran desde versiones anteriores a
la multiusuario.

**Configuración sin interfaz / por script**: define los secretos antes de
arrancar, ya sea `FREEAI_ADMIN_TOKEN` o un archivo `data/admin_token` (volumen
de Docker), y el asistente de configuración se aparta por completo. Ejemplo:

```bash
FREEAI_ADMIN_TOKEN="adm_$(openssl rand -base64 24 | tr -d '/+=')" \
  docker compose up --build
```

### 1.2 Docker Compose: con observabilidad

```bash
docker compose --profile observability up --build
```

Añade dos contenedores más: `prometheus:v2.54.1` y `grafana:11.2.2`. Grafana
viene aprovisionado con un datasource de Prometheus y el dashboard **Fontana —
Overview**. Consulta el [§ 3](#3-observabilidad) para más detalles.

Las credenciales por defecto de Grafana son `admin / admin`. Cámbialas con
`GRAFANA_USER` / `GRAFANA_PASSWORD` en el entorno.

### 1.3 Bare metal (sin Docker)

```bash
# Postgres must already be running
createuser -P freeai     # password: freeai (or whatever)
createdb -O freeai freeai

cd backend
pip install -r requirements.txt

export FREEAI_DATABASE_URL="postgresql+asyncpg://freeai:freeai@localhost:5432/freeai"
export FREEAI_MASTER_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export FREEAI_ADMIN_TOKEN="adm_$(openssl rand -hex 20)"

# Migrations happen automatically at startup by default
python run.py
```

O con workers explícitos:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4
```

Postgres guarda todo el estado, así que escalar workers es solo un parámetro:
los contadores de límite de peticiones, la cuarentena y la autenticación de
clientes sobreviven a los procesos adicionales.

### 1.4 Kubernetes

Todavía no hay un chart de Helm; este es el plano, con opiniones propias:

- Un Deployment `freeai` con 2 o más réplicas y `uvicorn --workers 1` por pod
  (que K8s cuente las réplicas, no uvicorn).
- `postgres` mediante un servicio gestionado (RDS, Cloud SQL, Supabase), no
  dentro del clúster salvo que conozcas bien tu operador.
- Un Secret con `FREEAI_DATABASE_URL`, `FREEAI_MASTER_KEY` y
  `FREEAI_ADMIN_TOKEN`.
- `FREEAI_AUTO_MIGRATE=false` en el Deployment, y las migraciones como un Job
  en un hook previo al despliegue (`alembic upgrade head`).
- `/api/health` como sonda de liveness y de readiness.
- `/metrics` recogido por tu operador de Prometheus con la misma configuración
  de scrape que [deploy/prometheus/prometheus.yml](../deploy/prometheus/prometheus.yml).

## 2. Variables de entorno

Lista completa. Todas llevan el prefijo `FREEAI_`, salvo las claves de
proveedor. Las analiza [backend/app/settings.py](../backend/app/settings.py).

| Variable | Valor por defecto | Finalidad |
|---|---|---|
| `FREEAI_DATABASE_URL` | `postgresql+asyncpg://freeai:freeai@localhost:5432/freeai` | URL asíncrona de SQLAlchemy. **Debe usar el driver `asyncpg`.** Con Compose, el servicio `freeai` usa `...@postgres:5432/...` (red interna de Docker). |
| `FREEAI_DB_ECHO` | `false` | Registra cada sentencia SQL (solo para desarrollo: muy ruidoso) |
| `FREEAI_DB_POOL_SIZE` | `10` | Tamaño del pool del motor por worker |
| `FREEAI_DB_MAX_OVERFLOW` | `20` | Huecos de desbordamiento |
| `FREEAI_AUTO_MIGRATE` | `true` | Ejecuta `alembic upgrade head` al arrancar |
| `FREEAI_DECISION_WORKER` | `inline` | `inline` ejecuta el worker de la cola de trabajos de decisión dentro del proceso de la API; `off` lo deja en manos de procesos `freeai-worker` independientes. Consulta [Modelos de decisión](#modelos-de-decisión). |
| `FREEAI_ADMIN_TOKEN` | autogenerado | Token estático para `/api/*` (solo el flujo heredado con token de administración). Si falta, se autogenera en `data/admin_token` (chmod 600). |
| `FREEAI_ADMIN_TOKEN_PATH` | `backend/data/admin_token` | Cambia dónde se guarda el token de administración autogenerado. |
| `FREEAI_MASTER_KEY` | autogenerada | Clave maestra Fernet para el cifrado de las claves de API de los proveedores. Si falta, se autogenera en `data/.master_key` (chmod 600). |
| `FREEAI_MASTER_KEY_PATH` | `backend/data/.master_key` | Cambia la ubicación en disco de la clave maestra. |
| `FREEAI_REQUIRE_AUTH` | `false` | Fuerza la autenticación en `/v1/*` incluso sin clientes. Desactiva el modo bootstrap. |
| `FREEAI_LEGACY_INITIAL_SETUP` | `false` | Reactiva el antiguo asistente con token de administración en lugar del flujo por defecto de usuario y contraseña. |
| `FREEAI_REQUIRE_BOOTSTRAP_HEADER` | `false` | Modo paranoico: la clave maestra y el token de bootstrap deben pegarse a mano en la interfaz. Es el valor adecuado para instancias expuestas directamente a internet en el primer arranque. |
| `FREEAI_BOOTSTRAP_TOKEN_PATH` | `backend/data/.bootstrap_token` | Cambia la ubicación en disco del token de bootstrap de un solo uso. |
| `FREEAI_JWT_SECRET` | autogenerado | Secreto HMAC usado para firmar los JWT de acceso y de renovación. Si no se define, se autogenera en `data/.jwt_secret`. Es independiente de la clave maestra a propósito. |
| `FREEAI_JWT_SECRET_PATH` | `backend/data/.jwt_secret` | Cambia la ubicación en disco del secreto JWT. |
| `FREEAI_JWT_ACCESS_EXPIRE_MINUTES` | `15` | Duración de los tokens de acceso. |
| `FREEAI_JWT_REFRESH_EXPIRE_DAYS` | `7` | Duración de los tokens de renovación. |
| `FREEAI_CORS_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | Lista separada por comas |
| `FREEAI_LOG_LEVEL` | `INFO` | Nivel de log raíz |
| `FREEAI_LOG_FORMAT` | `console` | `console` (desarrollo, con colores) o `json` (producción, para agregadores de logs) |
| `GROQ_API_KEY` | — | Siembra la columna `providers.groq.api_key` en el primer arranque si está vacía |
| `GEMINI_API_KEY` | — | Lo mismo para gemini |
| `MISTRAL_API_KEY` | — | Lo mismo para mistral |
| `OPENROUTER_API_KEY` | — | Lo mismo para openrouter |
| `COHERE_API_KEY` | — | Lo mismo para cohere |

> NVIDIA NIM no tiene siembra por variable de entorno: define su clave desde la
> interfaz o desde `/api/me/providers`. Cerebras y HuggingFace se eliminaron en
> la 0.12.0; `FREEAI_HF_API_KEY` todavía se acepta, pero se ignora.

**Las variables de entorno de los proveedores son una comodidad**, no una
fuente permanente. Solo se leen al arrancar, al sembrar los valores por defecto.
Después, las claves viven en la base de datos y la interfaz de administración
es la fuente de verdad. Si rotas una clave mediante una variable de entorno
después de la siembra inicial, el valor nuevo se ignora.

## 3. Observabilidad

### 3.1 Logs estructurados

Cada línea de log es JSON (cuando `FREEAI_LOG_FORMAT=json`) con un conjunto de
campos compartido:

```json
{
  "event": "completed",
  "level": "info",
  "logger": "freeai.orchestrator",
  "timestamp": "2026-04-11T19:42:00",
  "request_id": "a1b2c3d4e5f6g7h8",
  "method": "POST",
  "path": "/v1/chat/completions",
  "provider": "groq",
  "strategy": "coding",
  "latency_ms": 487,
  "tokens": 320,
  "chain": ["groq"]
}
```

El `request_id` es el hilo conductor: se adjunta a todas las líneas de log
dentro de una petición gracias a los contextvars de `structlog` y se devuelve
como `X-Request-ID` en la respuesta. Un cliente que registre un error puede
enviarte el request_id y tú haces `grep request_id=… logs.json` para obtener
toda la historia del lado del servidor.

Eventos clave que verás:

| `event` | Nivel | Cuándo |
|---|---|---|
| `freeai_ready` | info | Arranque, tras las migraciones y la siembra |
| `bootstrap_mode` | warn | Arranque, si no existen clientes y la autenticación no es obligatoria |
| `seeded_default_providers` | info | Primera ejecución, por cada proveedor sembrado |
| `seeded_builtin_strategies` | info | Primera ejecución, por cada estrategia sembrada |
| `dispatching` | info | Antes de cada llamada a un proveedor, con `provider`, `strategy`, `attempt` |
| `retrying transient error` | info | Antes de un reintento en el mismo proveedor |
| `auto_strategy` | info | Cuando se resuelve `strategy=auto`: incluye el `language` detectado y todas las señales |
| `provider over capacity, skipping` | info | Cuando `try_reserve` devuelve None |
| `completed` | info | Completion correcta |
| `provider failed` | warn | Un proveedor falló; incluye `kind` y `message` |
| `initial_setup_completed` | info | La configuración inicial desde la interfaz guardó el hash de administración y, opcionalmente, claves de proveedor |
| `unhandled_exception` | error | El middleware capturó algo que no era un `ProviderError` |

### 3.2 Métricas de Prometheus

Expuestas en `GET /metrics` (público, sin autenticación). Inventario de
métricas:

**Superficie HTTP**
- `freeai_http_requests_total{method, path, status}`: contador
- `freeai_http_request_duration_seconds{method, path}`: histograma, buckets
  `(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30)`

**Despacho a proveedores**
- `freeai_provider_calls_total{provider, outcome}`: contador. Valores de
  outcome: `success`, `server_error`, `rate_limited`, `auth`, `network`,
  `client_error`, `parsing`, `empty_response`, `content_filtered`,
  `deadline`, `unknown`.
- `freeai_provider_call_duration_seconds{provider}`: histograma, buckets
  `(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60)`

**Orquestador**
- `freeai_orchestrator_fallbacks_total{from_provider, to_provider}`: contador
- `freeai_provider_circuit_breaker_trips_total{provider}`: contador. Suma uno
  cada vez que el breaker pone `healthy=false` para algún usuario de ese
  proveedor (consulta [ARCHITECTURE.es.md § 4 Circuit breaker](ARCHITECTURE.es.md#circuit-breaker-y-presupuesto-de-reintentos)).
  Un ritmo repentino de disparos es una señal fuerte de que un proveedor
  externo está degradado para una parte significativa de tus usuarios.

**Modelos de decisión**
- `freeai_decision_requests_total{provider, model, outcome}`: contador.
  Valores de outcome: `success`, cualquier valor de `ErrorKind`,
  `skipped_capability`, `skipped_quota`, `skipped_budget`,
  `skipped_conversion`.
- `freeai_decision_fallbacks_total{reference_model, candidate_model}`: un
  modelo de respaldo respondió en lugar del principal.
- `freeai_decision_conversions_total`: respuestas convertidas mediante un mapa
  aprobado.
- `freeai_decision_jobs_queued`: gauge, trabajos en espera.
- `freeai_decision_jobs_dead`: gauge, trabajos que agotaron sus intentos
  (consulta [Trabajos muertos](#trabajos-muertos)).
- `freeai_decision_oldest_job_age_seconds`: gauge; un valor creciente significa
  que los workers están parados, son pocos, o que la cola está diferida por las
  cuotas.

**Aviso de cardinalidad**: `freeai_http_requests_total` usa actualmente el
`request.url.path` en bruto, así que `/api/providers/groq` y
`/api/providers/gemini` producen series distintas. Si añades rutas controladas
por el usuario, la cardinalidad se disparará: mantén acotados los valores de las
etiquetas.

### 3.3 Dashboard de Grafana

Dashboard incluido: **Fontana — Overview** ([deploy/grafana/dashboards/freeai-overview.json](../deploy/grafana/dashboards/freeai-overview.json)).
Solo está disponible con el perfil `observability`.

Paneles:

1. Tasa de peticiones HTTP por estado
2. Latencia HTTP p50/p95/p99
3. Llamadas a proveedores por resultado (apiladas)
4. Llamadas a proveedores por proveedor (apiladas)
5. Latencia p95 por proveedor
6. Transiciones de respaldo (`{from_provider → to_provider}`)
7. Tasa de éxito: panel de estadística (umbrales de semáforo: rojo < 90 %, naranja < 98 %, verde ≥ 98 %)
8. Llamadas totales (última hora): panel de estadística
9. Tasa de respaldo: panel de estadística
10. Proveedores distintos vistos: panel de estadística

Para añadir tus propios paneles, edita el JSON y ejecuta `docker compose restart
grafana`: el aprovisionador vuelve a aplicarlo al arrancar. O edita desde la
interfaz y exporta.

### 3.4 Analítica integrada

El frontend tiene una pestaña **Analytics** que lee `/api/analytics`. Es
independiente de Prometheus y cubre una ventana más larga (7 días como máximo)
a partir de `usage_events`. Úsala cuando:

- No tengas Prometheus configurado
- Necesites desgloses por cliente o por estrategia (Prometheus no tiene esas
  etiquetas)
- Quieras conservar el historial incluso tras reinicios (la retención de
  Prometheus es cosa suya)

### Modelos de decisión

La cola de trabajos de decisión vive en Postgres (`decision_jobs`); no hay
ningún broker de por medio. Por defecto, el proceso de la API ejecuta el worker
(`FREEAI_DECISION_WORKER=inline`).

**Escalar workers.** Para sacar el trabajo de la API: define
`FREEAI_DECISION_WORKER=off` en el servicio `freeai` y activa el servicio
`freeai-worker` comentado en `docker-compose.yml` (`command: python -m app.decisions.worker`,
con `FREEAI_AUTO_MIGRATE: "false"`). Las réplicas son seguras: los trabajos se
reclaman con `FOR UPDATE SKIP LOCKED` y un lease de 60 s, y el refit por horas
se deduplica mediante una clave única, así que dos workers nunca hacen el mismo
trabajo. El worker se detiene limpiamente con SIGTERM / SIGINT. Los trabajos
cerrados con más de 7 días se purgan cada hora desde el proceso de la API
(`lifecycle`), no desde el worker. Un trabajo que no puede reservar cuota de
muestreo en sombra (shadow) se aplaza 15 minutos sin gastar un intento; uno
bloqueado por el tope de calibración de pago espera hasta el primer día del mes
UTC siguiente.

**Comprobar los proveedores reales.** `scripts/check_decision_providers.py`
hace una llamada real mínima a cada proveedor de decisión cuya clave exportes.
Es solo manual (no lo ejecutes nunca desde la CI), gasta cuota real, nunca
imprime las claves y termina con código 1 si falló algún proveedor con clave.
Las claves se toman del entorno: `FREEAI_CHECK_CLOUDFLARE_KEY`,
`FREEAI_CHECK_CLOUDFLARE_ACCOUNT_ID`, `FREEAI_CHECK_LIQUID_KEY`,
`FREEAI_CHECK_PERPLEXITY_KEY`, `FREEAI_CHECK_TYPESAFE_KEY` y
`FREEAI_CHECK_OPENROUTER_KEY`. Ejecútalo tras añadir una clave, o cuando un
adaptador empiece a fallar: los adaptadores de Liquid, Perplexity y Cloudflare
se escribieron a partir de la documentación pública y están marcados como
suposiciones en su código fuente hasta que se verifiquen de este modo.

#### Trabajos muertos

Un trabajo pasa a `dead` tras 5 intentos fallidos (backoff `min(30 * 2^(n-1), 3600)` s).
Los encontrarás en Providers > DECISION > STUCK JOBS o con
`GET /api/decisions/jobs?status=dead`, y puedes vigilar
`freeai_decision_jobs_dead`. Lee `last_error`, corrige la causa (clave, cuota,
caída del proveedor) y:

- Trabajos `refit`: reintenta con `POST /api/decisions/jobs/{id}/retry`.
- Los trabajos `shadow` y `batch_item` no se pueden reintentar: su payload se
  borra al cerrarse. Vuelve a subir el lote; las muestras en sombra perdidas
  simplemente se vuelven a muestrear.

## 4. Copia de seguridad y restauración

### 4.1 Qué respaldar

| Tabla | ¿Crítica? | Por qué |
|---|---|---|
| `providers` | **sí** | Contiene las claves de API cifradas |
| `clients` | **sí** | Perderla rompe toda la autenticación de entrada |
| `strategies` | sí | Las personalizadas son tu configuración |
| `app_config` | sí | Estrategia por defecto y bandera de respaldo (fallback) |
| `provider_stats` | no | Se regenera en el primer uso |
| `rate_events` | no | Perderla significa que el primer minuto parece frío |
| `usage_events` | depende | Analítica histórica: respáldala si informas sobre ella |

Respalda también, **fuera de la base de datos**:

- **`FREEAI_MASTER_KEY`**: sin ella, las claves de proveedor cifradas no sirven
  de nada. Lo mismo vale para `data/.master_key` si dejas que la aplicación la
  autogenere. **Es el secreto más importante.**
- `FREEAI_ADMIN_TOKEN`: importancia menor; puedes rotarlo cuando quieras.

### 4.2 Script de copia de seguridad

```bash
#!/usr/bin/env bash
set -euo pipefail
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=/backups

# Config tables (small, back up daily)
pg_dump -U freeai -d freeai \
  --table=providers --table=clients \
  --table=strategies --table=app_config \
  --data-only --format=custom \
  -f "$OUT/freeai-config-$STAMP.dump"

# Usage events (big, back up less often if you care)
pg_dump -U freeai -d freeai \
  --table=usage_events \
  --data-only --format=custom \
  -f "$OUT/freeai-usage-$STAMP.dump"

# Master key — plain cp, chmod 600
install -m 600 /app/backend/data/.master_key "$OUT/master-key-$STAMP"
```

### 4.3 Restauración

Primero el esquema (con Alembic) y después los datos:

```bash
# Fresh database — run migrations
FREEAI_DATABASE_URL=... alembic upgrade head

# Restore config + usage
pg_restore -U freeai -d freeai --data-only freeai-config-*.dump
pg_restore -U freeai -d freeai --data-only freeai-usage-*.dump

# Put the master key back
cp master-key-* /app/backend/data/.master_key
chmod 600 /app/backend/data/.master_key
```

Una clave maestra equivocada hace que las claves de API de los proveedores se
descifren como basura y que las llamadas a `/v1/*` fallen con errores `auth`
(porque el proveedor rechaza el bearer token corrupto). Si te encuentras en
este estado sin copia de la clave maestra, vacía `providers.api_key_encrypted`
y vuelve a introducir las claves desde la interfaz.

## 5. Ejecutar detrás de un proxy inverso

Configuración típica: Fontana enlazado a `127.0.0.1:8000`, con nginx/traefik
terminando TLS por delante.

**nginx:**

```nginx
upstream freeai { server 127.0.0.1:8000; }

server {
    listen 443 ssl http2;
    server_name freeai.example.com;

    # TLS config omitted

    location / {
        proxy_pass         http://freeai;
        proxy_http_version 1.1;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_set_header   X-Request-ID      $request_id;

        # Streaming — don't buffer SSE
        proxy_buffering off;
        proxy_cache     off;
        proxy_read_timeout 300s;
    }

    # Optionally gate /metrics to internal only
    location = /metrics {
        allow 10.0.0.0/8;
        deny all;
        proxy_pass http://freeai;
    }
}
```

Cosas que debes dejar bien:

- **`proxy_buffering off`** en el endpoint de chat: si no, nginx retiene toda la
  respuesta SSE antes de enviarla al cliente y el streaming parece
  completamente roto.
- **`X-Forwarded-For` / `X-Forwarded-Proto`**: FastAPI no tiene activado por
  defecto un middleware `ProxyHeaders`. Si necesitas la IP real del cliente en
  los logs, añade uno o fíate tú mismo de la cabecera.
- **Expón `/metrics` solo internamente**: no tiene autenticación. Cualquiera con
  la URL puede leer recuentos y latencias. No es un desastre de seguridad (no
  hay secretos), pero es higiene básica.

## 6. Solución de problemas

### «admin auth required» en cada petición de administración

- Comprueba que envías `X-Admin-Token: adm_…` o
  `Authorization: Bearer adm_…`.
- Si ejecutas en Docker y el token se autogeneró, recupéralo:
  `docker compose exec freeai cat /app/backend/data/admin_token`.
- Si lo perdiste, borra el archivo y reinicia: se generará uno nuevo.

### Todos los proveedores aparecen como «no key» en la interfaz

El trabajo de siembra rellena la tabla `providers`, pero deja
`api_key_encrypted` a NULL. Puedes:

- Pegar las claves en la interfaz de administración
- Definir las variables de entorno **antes del primer arranque**:
  `GROQ_API_KEY`, etc. Solo se recogen en el momento de la siembra.

### Todo funciona, pero los streams llegan en un único bloque grande

Normalmente es un problema de buffering del proxy. Comprueba:

- nginx: `proxy_buffering off`
- cloudflare: el streaming solo se admite en planes de pago para respuestas que
  no sean HTML
- traefik: el middleware `buffering` no está activo en esta ruta

Verifícalo llamando a Fontana directamente, sin pasar por el proxy: si el stream
va bien así, el problema es el proxy.

### «no provider configured/available» en todas las peticiones

- `GET /api/providers`: ¿hay alguno habilitado y con `has_key: true`?
- `GET /api/providers`: ¿hay algún proveedor con `healthy: false`? Si todos
  están en cuarentena, ninguno puntúa lo bastante alto. Ejecuta
  `POST /api/providers/{name}/reset` para limpiarlo.
- `SELECT * FROM provider_stats;`: mira `quarantined_until` y
  `consecutive_failures`.

### Arranque lento

- `FREEAI_AUTO_MIGRATE=true` con una base de datos nueva: las migraciones
  tardan unos segundos. Los arranques siguientes son instantáneos.
- Busca en los logs el par `running_migrations` / `migrations_done`.

### Misterio del límite de peticiones («503 pero apenas lo estoy usando»)

Causas posibles:

1. **Se alcanzó el límite de peticiones por cliente**: tu clave de cliente
   tiene un `rpm_limit` muy bajo. Compruébalo en la interfaz o con
   `SELECT * FROM clients`.
2. **Se alcanzó el límite de peticiones del proveedor**: el proveedor nos
   devolvió un 429 y estamos esperando el `Retry-After`. Mira
   `provider_stats.quarantined_until`.
3. **Todos los proveedores agotaron su rpd**: mira `rate_events` con la consulta
   de [DATABASE.es.md § 6](DATABASE.es.md#6-conectarse-para-consultas-puntuales).

### El circuit breaker se dispara demasiado (o demasiado poco)

Síntoma: un proveedor sano acaba una y otra vez en cuarentena, o uno inestable
se sigue eligiendo siempre.

Comprueba el estado actual para un usuario concreto:

```sql
SELECT provider_name, healthy, consecutive_failures,
       to_timestamp(quarantined_until) AS quar_until,
       cooldown_level, last_error_kind, substr(last_error,1,80) AS err
FROM provider_stats WHERE user_id = 1 ORDER BY provider_name;
```

Si `consecutive_failures` sube rápido en un proveedor, el proveedor está
realmente degradado. Si sube rápido en **todos**, el problema probablemente está
en el lado del cliente (payloads incorrectos, red entre el cliente y Fontana).
Ajusta las columnas `app_config.circuit_breaker_*`: consulta
[API.es.md § Fallback robustness tunables](API.es.md#ajustes-de-robustez-del-respaldo-app_config).

Para levantar a mano una cuarentena atascada en un proveedor:

```sql
UPDATE provider_stats
SET healthy=true, consecutive_failures=0, quarantined_until=0,
    cooldown_level=0, recent_failures_started_at=0
WHERE user_id=1 AND provider_name='groq';
```

El contador de Prometheus `freeai_provider_circuit_breaker_trips_total{provider}`
es la mejor señal de alerta temprana: una alerta con
`rate(trips_total[5m]) > 0.5` detecta la mayoría de los incidentes reales.

### Streams que parecen atascados a mitad de la respuesta

Fontana añade un **timeout de inactividad** a los streams de los proveedores (por
defecto 45 s sin ningún chunk). Si un proveedor acepta la petición pero nunca
envía bytes, el orquestador lanza `NETWORK` y pasa al respaldo, **salvo** que
ya se hayan enviado bytes, en cuyo caso el stream se aborta junto con el
cliente. Ajústalo con `app_config.stream_idle_timeout_s`. Un valor demasiado
bajo (p. ej. 10 s) cortará respuestas legítimamente lentas de modelos de
razonamiento; uno demasiado alto (más de 2 min) deja que un proveedor caído
retenga al cliente indefinidamente.

### Peticiones que tardan demasiado o terminan en `deadline`

Una petición de chat puede buscar respuesta durante 90 s en total. Si los
clientes reciben `kind: deadline` (504), los proveedores han sido demasiado
lentos: mira `freeai_provider_call_duration_seconds` y baja la prioridad del
lento. Para cambiar el límite (`0` lo quita; se aplica desde la siguiente
petición):

```sql
UPDATE app_config SET request_deadline_s = 120;
```

Mantenlo por debajo del timeout de tus clientes y de tu proxy inverso.

### Contadores de límite de peticiones incorrectos tras una ráfaga de reintentos del cliente

Síntoma: `provider_stats.consecutive_failures` sigue creciendo aunque ninguna
llamada real a un proveedor falle; `rate_events` tiene muchas filas del mismo
usuario pero `usage_events` muestra muy pocas.

Las peticiones canceladas (el cliente agotó el tiempo y abandonó) solían dejar
reservas de `rate_events` sin confirmar. Ahora todos los endpoints envuelven el
despacho en un `try/finally` que revierte la reserva al cancelar. Si ves este
síntoma con el código actual, por favor informa de la reproducción exacta.

### Pool de conexiones de Postgres agotado

Síntoma: las peticiones se cuelgan unos ~30 s y luego devuelven 504. Causa: el
tamaño del pool × los workers supera el `max_connections` de Postgres, o una
consulta lenta está bloqueando una conexión.

Soluciones:

- Reduce `FREEAI_DB_POOL_SIZE` × el número de workers para que quepa dentro del
  `max_connections` de Postgres
- Busca consultas de larga duración: `SELECT pid, query, now() - query_start FROM pg_stat_activity WHERE state = 'active' ORDER BY query_start;`
- Ejecuta `EXPLAIN ANALYZE` sobre las lentas: normalmente falta un índice en una
  columna añadida en una migración reciente.

## 7. Actualización

1. Descarga la nueva imagen / el nuevo código
2. Lee el changelog y las migraciones nuevas en `alembic/versions/`
3. Si tienes `FREEAI_AUTO_MIGRATE=true`, al arrancar la nueva versión se
   ejecutan las migraciones automáticamente
4. Si `auto_migrate=false`, ejecuta `alembic upgrade head` antes de dirigir
   tráfico
5. Vigila en los logs `freeai_ready` y `migrations_done`
6. Comprueba que la aplicación responde: `curl http://localhost:8000/api/health`
   debería devolver `{"status":"ok"}`

Rollback: las migraciones tienen `downgrade()`, pero no lo hemos probado.
**Si vuelves atrás cruzando el límite de una migración, restaura la copia de
seguridad**: es más seguro que fiarse de downgrades sin probar.
