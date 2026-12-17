[English](DEVELOPMENT.md) | Español

# Guía de desarrollo

> Cómo ejecutar los tests, añadir un proveedor, añadir una estrategia, trabajar
> en el frontend y seguir las convenciones del proyecto al hacer cambios.

## 1. Inicio rápido

```bash
# Clone, get into the repo
cd fontana-llm

# One-shot bring-up (Postgres + Fontana)
docker compose up --build

# Or, for local Python dev with auto-reload (needs Postgres reachable from the host)
cd backend
pip install -r requirements.txt -r requirements-dev.txt
# Postgres is bound to 127.0.0.1:5444 by docker-compose, so either use that
# port locally or run a native Postgres on :5432 and point FREEAI_DATABASE_URL
# at it.
export FREEAI_DATABASE_URL="postgresql+asyncpg://freeai:freeai@localhost:5444/freeai"
export FREEAI_MASTER_KEY=devkey
export FREEAI_ADMIN_TOKEN=adm_devtoken
python run.py    # uvicorn with --reload
```

El frontend lo sirve la misma aplicación FastAPI: edita `frontend/*.{html,css,js}`
y recarga el navegador. No hay paso de compilación ni watcher.

## 2. Tests

### 2.1 Estructura

Hay 378 tests en total en [backend/tests/](../backend/tests/). Esta lista
resume los grupos principales en lugar de nombrar todos los archivos:

- **Puros** (sin base de datos ni Docker): `test_auto_strategy.py`, `test_crypto.py`,
  `test_known_models.py`, `test_responses_api.py` (traducción de la Responses API y
  compatibilidad con el SDK oficial), `test_rate_limit_handling.py` (cabeceras de
  límite de peticiones, tiempos de enfriamiento por modelo), `test_provider_catalog.py`
  (coherencia del catálogo, clasificación de errores, respaldo (fallback) de modelo
  por proveedor), `test_strategy_dsl.py`, `test_virtual_models.py`,
  `test_provider_robustness.py` (respuesta vacía / filtro de contenido / parseo de
  streaming), `test_orchestrator_retry_budget.py` (presupuesto de reintentos y
  kwargs del circuit breaker), `test_schema_tool_calls.py` (formas del payload
  compatible con OpenAI).
- **Con base de datos** (necesitan Postgres mediante testcontainers):
  `test_orchestrator.py`, `test_rate_repo.py`, `test_config_repo.py`,
  `test_usage_repo.py`, `test_usage_repo_rollup.py`,
  `test_strategy_repo.py`, `test_client_repo.py`,
  `test_client_rate_repo.py`, `test_main_endpoints.py`,
  `test_embeddings_providers.py`, `test_security_integration.py`,
  `test_setup_api.py`, `test_streaming.py`, `test_migration_0009.py`.

«Puro» significa sin base de datos, sin llamadas externas y sin Docker: un
ciclo rápido para iterar sobre proveedores, esquemas o la lógica de
puntuación. Ejecutarlos solos tarda un par de segundos.

### 2.2 Ejecutar los tests

```bash
cd backend

# Everything — needs Docker running (testcontainers spins up postgres)
pytest

# Only the pure tests — no Docker needed
pytest tests/test_auto_strategy.py tests/test_crypto.py tests/test_known_models.py

# One file, verbose
pytest tests/test_orchestrator.py -v

# One test
pytest tests/test_rate_repo.py::test_concurrent_reservations_respect_limit -v

# With coverage
pytest --cov=app --cov-report=term-missing
```

### 2.3 Cómo funcionan los tests con base de datos

[conftest.py](../backend/tests/conftest.py):

1. En el primer test que necesita base de datos, `_start_test_postgres()` levanta
   un `testcontainers.PostgresContainer` (descarga `postgres:16-alpine` de
   Docker Hub una sola vez). La URL se guarda en `FREEAI_DATABASE_URL`.
2. Un fixture de ámbito de sesión ejecuta `alembic upgrade head` contra esa base
   una sola vez.
3. Los fixtures de cada test usan `TRUNCATE … RESTART IDENTITY CASCADE` entre
   tests, mucho más rápido que recrear el esquema o tirar el contenedor.
4. Si Docker no está en marcha, el fixture de pytest hace `pytest.skip(...)` con
   un error claro, de modo que los tests puros siguen ejecutándose.

**CI con un Postgres ya existente**: define `FREEAI_TEST_DATABASE_URL` para
omitir el arranque del contenedor y usar tu propia instancia (debe estar vacía
y dedicada).

```bash
FREEAI_TEST_DATABASE_URL="postgresql+asyncpg://runner:runner@postgres:5432/freeai_test" pytest
```

### 2.4 Escribir tests nuevos

- Los tests con base de datos reciben un fixture `session: AsyncSession` (uno por
  test, con commit automático). Usa `seeded_session` si quieres tener ya
  insertados los proveedores por defecto.
- Usa `pytest.mark.asyncio` (en `pytest.ini` tenemos `asyncio_mode = auto`, así
  que muchas veces puedes omitir el decorador, aunque ponerlo explícito no hace
  daño).
- Para simular proveedores, mira `FakeProvider` en
  [test_orchestrator.py](../backend/tests/test_orchestrator.py). Parchea
  `Orchestrator._build_provider` para que devuelva los simulados por nombre en
  lugar de construir adaptadores reales.
- No llames a las APIs reales de los proveedores en los tests. Hoy los
  adaptadores no tienen mocks de `respx`/httpx; si añades tests a nivel de
  adaptador, usa `respx` (está en `requirements.txt`).

## 3. Añadir un proveedor

Es la ampliación más habitual. El trabajo se divide en cuatro pasos, por orden:

### 3.1 Escribir el adaptador

Si el proveedor habla el formato de red compatible con OpenAI
(`/v1/chat/completions` con `messages`, `temperature`, `stream`,
`choices[0].message.content`), tienes suerte: basta con heredar de
[OpenAICompatibleProvider](../backend/app/providers/openai_compat.py) y ya
está:

```python
# backend/app/providers/together_provider.py
from .openai_compat import OpenAICompatibleProvider

class TogetherProvider(OpenAICompatibleProvider):
    name = "together"
    BASE_URL = "https://api.together.xyz/v1/chat/completions"
    supports_vision = True   # set True if the provider accepts image_url content blocks
    request_timeout = 60.0
```

Si necesita cabeceras adicionales (como OpenRouter, que pide un Referer),
sobrescribe `_extra_headers`. Si su autenticación es distinta, sobrescribe
`_auth_headers`.

**Soporte de visión:** pon `supports_vision = True` en los proveedores que
aceptan bloques de contenido `image_url`. Los proveedores compatibles con
OpenAI reciben el contenido multimodal tal cual. Para los que no son
compatibles con OpenAI (como Gemini), implementa en el adaptador la
traducción de `image_url` al formato de imagen nativo del proveedor.

Si el formato de red **no** es compatible con OpenAI (como Gemini o Cohere),
consulta [gemini_provider.py](../backend/app/providers/gemini_provider.py) o
[cohere_provider.py](../backend/app/providers/cohere_provider.py) para ver el
patrón: hereda directamente de `BaseProvider`, implementa `complete()` y,
opcionalmente, `stream()`, y usa `self._raise_for_status(resp)` para el mapeo
de errores.

### 3.2 Registrarlo

En [backend/app/providers/\_\_init\_\_.py](../backend/app/providers/__init__.py):

```python
from .together_provider import TogetherProvider

PROVIDER_REGISTRY: dict[str, type[BaseProvider]] = {
    # existing …
    "together": TogetherProvider,
}
```

### 3.3 Sembrar una fila por defecto

En [backend/app/repositories/config_repo.py](../backend/app/repositories/config_repo.py)
añade a `DEFAULT_PROVIDERS`:

```python
"together": ProviderConfigDTO(
    name="together",
    rpm_limit=60,
    rpd_limit=1000,
    weight=0.7,
    tags=["fast", "variety"],
    default_model="meta-llama/Llama-3.3-70B-Instruct-Turbo-Free",
),
```

Las etiquetas (tags) deben coincidir con el vocabulario de etiquetas de las
estrategias (consulta el apartado 4 más abajo).

### 3.4 Añadir modelos conocidos

En [backend/app/providers/known_models.py](../backend/app/providers/known_models.py):

```python
KNOWN_MODELS["together"] = [
    KnownModel("meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", 131000, ["chat"]),
    KnownModel("deepseek-ai/DeepSeek-V3", 64000, ["chat", "reasoning"]),
]
```

El test [test_known_models_populated](../backend/tests/test_known_models.py)
exige que todos los proveedores del registro tengan al menos un modelo
conocido: la CI te avisará a gritos si te saltas este paso.

### 3.5 Opcional: sembrar desde una variable de entorno

Si quieres que `TOGETHER_API_KEY` se recoja en el primer arranque, añádela a
[backend/app/settings.py](../backend/app/settings.py) (como un campo nuevo
`Optional[str]`) y a `provider_env_keys`.

### 3.6 Probarlo

```bash
# unit-level
pytest tests/test_known_models.py -v

# manually
export TOGETHER_API_KEY=...
python run.py
# UI → Providers tab → together should appear, drop in a key
# Playground → force provider = together → run a prompt
```

## 4. Añadir una estrategia

Hay dos tipos: **integradas** (en el código, sembradas al arrancar, no se
pueden borrar desde la interfaz) y **personalizadas** (se crean por completo en
tiempo de ejecución mediante la API).

### 4.1 Integrada

Edita [backend/app/repositories/strategy_repo.py](../backend/app/repositories/strategy_repo.py):

```python
BUILTIN_STRATEGIES: list[StrategyDTO] = [
    # existing …
    StrategyDTO(
        "rag",
        ["rag", "quality"],
        "Prefer RAG-tuned models with good reasoning",
        is_builtin=True,
    ),
]
```

`seed_builtins_if_missing()` es idempotente: las bases de datos existentes
recibirán la fila nueva en el siguiente arranque.

### 4.2 Personalizada (sin cambios de código)

```bash
curl -X POST http://localhost:8000/api/strategies \
  -H "X-Admin-Token: adm_…" \
  -H "Content-Type: application/json" \
  -d '{"name": "mine", "tags": ["coding", "fast"], "description": "my thing"}'
```

O desde la pestaña **Strategy** de la interfaz.

### 4.3 El vocabulario de etiquetas

Las estrategias hacen referencia a etiquetas que anuncian los proveedores. Son
cadenas de texto simples, sin enum, así que nada te impide inventar etiquetas
nuevas, pero cualquier estrategia que use una etiqueta que ningún proveedor
tenga ordenará a todos los proveedores solo por su peso.

Uso actual de las etiquetas (según `DEFAULT_PROVIDERS`):

| Etiqueta | Proveedores que la tienen |
|---|---|
| `fast` | groq, mistral, cohere |
| `cheap` | groq, mistral |
| `quality` | gemini, openrouter, nvidia |
| `coding` | groq, mistral, nvidia |
| `reasoning` | groq, gemini, openrouter, nvidia |
| `vision` | gemini |
| `long_context` | gemini |
| `embeddings` | gemini, mistral |
| `audio` | groq |
| `rag` | cohere |
| `variety` | openrouter, nvidia |

Si añades una etiqueta nueva, tienes dos opciones:

- añadirla al array `tags` de un proveedor existente (mediante
  `PATCH /api/providers/{name}` o editando `DEFAULT_PROVIDERS`) para que la
  estrategia tenga algo que puntuar,
- o asumir que la estrategia no hará nada hasta que un proveedor futuro la
  reclame.

## 5. Cambios en la base de datos

### 5.1 Migración nueva

```bash
cd backend
alembic revision -m "add_something"
# edit alembic/versions/NNNN_add_something.py
alembic upgrade head
```

La autogeneración está soportada, pero no es de fiar: **revisa siempre el
archivo generado**. Las funcionalidades específicas de Postgres (valores por
defecto de arrays, valores por defecto de servidor como `EXTRACT(EPOCH FROM
NOW())`, funciones plpgsql) suelen requerir SQL a mano. Mira
[0001_initial_schema.py](../backend/alembic/versions/0001_initial_schema.py)
para ver el patrón.

### 5.2 Actualizar un modelo ORM

Si añades, quitas o renombras una columna, necesitas **las dos cosas**:

1. Actualizar el modelo en [backend/app/db/models.py](../backend/app/db/models.py).
2. Escribir una migración. No te limites a cambiar el modelo: las bases de datos
   antiguas quedarían desincronizadas con el código.

### 5.3 Añadir un método nuevo a un repositorio

El patrón de repositorio de este proyecto tiene una regla poco habitual:
**devolver DTOs, no filas del ORM**. El motivo es que la vida de la sesión está
ligada a una sola petición HTTP. Si un repositorio devolviera filas del ORM, el
llamante tendría objetos cuya sesión podría cerrarse de repente. Los DTOs nos
desacoplan de eso.

```python
@dataclass
class FoobarDTO:
    id: int
    name: str

class FoobarRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, id: int) -> Optional[FoobarDTO]:
        row = await self.session.get(FoobarRow, id)
        return self._to_dto(row) if row else None

    @staticmethod
    def _to_dto(row: FoobarRow) -> FoobarDTO:
        return FoobarDTO(id=row.id, name=row.name)
```

Añade siempre el repositorio nuevo a
[backend/app/repositories/\_\_init\_\_.py](../backend/app/repositories/__init__.py).

## 6. El frontend

Stack: **HTML + CSS + JS puros, sin paso de compilación y sin framework**. Tres
archivos:

- [frontend/index.html](../frontend/index.html): estructura
- [frontend/styles.css](../frontend/styles.css): tema de sala de control brutalista
- [frontend/app.js](../frontend/app.js): selector de pestañas, autenticación de
  administrador, llamadas a la API, gráficos de analítica (SVG, sin Chart.js)

### 6.1 Convenciones

- **La estética no es opcional.** Las decisiones de diseño (JetBrains Mono +
  Fraunces, paleta hueso/carbón/ámbar, sombras duras, esquinas ASCII) son la
  personalidad del producto. Si añades interfaz nueva, imita los componentes
  existentes: mira `.provider-card`, `.strategy-card` y `.chart-card` como
  guía.
- **Sin dependencias.** Las fuentes vienen de Google Fonts (los dos enlaces al
  principio de `index.html`). Cualquier otra cosa es inaceptable.
- **SVG en lugar de Canvas** para los gráficos: es más fácil de inspeccionar,
  de estilizar con CSS y encaja mejor con el resto de la estética.
- **El estado vive en closures**, no en un contenedor de estado. A este tamaño,
  el valor de una librería de componentes es menor que su coste cognitivo.
- `adminApi(path, opts)` envuelve las peticiones de administración con
  `X-Admin-Token` y el tratamiento del 401. Úsala para todo lo que toque
  `/api/*`. Para `/v1/*` (el playground) llama directamente a `fetch()`.

### 6.2 Añadir una pestaña

Añade una entrada al `.ribbon` de `index.html`, un cuerpo `<section class="panel"
data-panel="...">` y engánchalo en el bloque del selector de pestañas, cerca
del principio de `app.js`. Si la pestaña carga datos bajo demanda, llama a su
función de refresco desde el manejador de `data-tab`: mira cómo lo hacen
Clients, Analytics y Strategy.

### 6.3 Probar el frontend

No hay tests automáticos del frontend. El procedimiento para verificar los
cambios es:

1. `docker compose up` (o `python run.py`)
2. Abre `http://localhost:8000`
3. Introduce el token de administrador (cópialo de los logs)
4. Recorre todas las pestañas, especialmente la que hayas cambiado
5. Lanza el Playground con `stream: true` para ejercitar SSE si has tocado la
   ruta de streaming
6. Recarga con las devtools abiertas y busca errores de consola y peticiones
   fallidas

## 7. Convenciones de código

- **Anotaciones de tipo en todo.** El código está escrito esperando que se pase
  `mypy` o Pyright, aunque la CI todavía no lo exige.
- **Los docstrings explican el *porqué*, no el *qué*.** El «qué» es el código.
  El «porqué» (compromisos, trampas, invariantes) es lo que tu yo del futuro
  olvidará. Los mejores docstrings de este repositorio están en
  `rate_tracker.py` (obsoleto), `orchestrator.py` y `rate_repo.py`: léelos para
  captar el estilo.
- **Los errores deben estar tipados.** Nunca `raise Exception(...)` ni `raise`
  a secas fuera de los tests. Si es un problema a nivel de proveedor,
  `ProviderError(kind=...)`. Si es a nivel HTTP, `HTTPException(status_code=...)`.
- **Los logs deben ser estructurados.** `log.info("event_name", key=value)`, no
  f-strings. El nombre del `event` es lo que buscarás con grep.
- **Nada de `print`.** No aparecen en la salida de logs en JSON.
- **Sin emojis en el código ni en la documentación**, salvo que el usuario los
  pida expresamente.
- **Mejor editar que crear.** No añadas archivos nuevos para cosas que caben en
  uno existente.

## 8. Convenciones de commits

No hay un formato impuesto de forma estricta. Mantén la primera línea en 72
caracteres o menos y empiézala con un verbo (`add`, `fix`, `refactor`,
`remove`). Si el cambio no es obvio, escribe un cuerpo que explique el *porqué*.
Los mensajes de commit quedan para siempre en `git blame`, y la revisión de
código más la memoria son baratas: dedica esos 30 segundos.

Ejemplos del historial del proyecto que salieron bien:

```
fix rate_repo.snapshot ignoring expired quarantine

The `and stats.healthy` at the end of `healthy = healthy and stats.healthy`
was shadowing the just-computed quarantine-expired case, so a provider that
had been quarantined and should now be back up looked dead forever.
```

```
add streaming support to gemini provider

Gemini doesn't speak OpenAI-style SSE — it has its own streamGenerateContent
endpoint with ?alt=sse. Implemented a separate stream() rather than trying
to shoehorn it into OpenAICompatibleProvider.
```

## 9. Mapa de archivos del proyecto

```
fontana-llm/
├── docs/
│   ├── ARCHITECTURE.md      (layering, flows, decisions)
│   ├── API.md               (endpoint reference)
│   ├── DATABASE.md          (schema, migrations, plpgsql function)
│   ├── OPERATIONS.md        (deploy, observe, back up)
│   ├── DEVELOPMENT.md       (this file)
│   └── REVIEW.md            (critical analysis + improvement backlog)
├── backend/
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── pytest.ini
│   ├── requirements.txt
│   ├── run.py               (uvicorn launcher)
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/        (migrations)
│   ├── app/                 (the FastAPI app, 18 modules)
│   └── tests/               (272 pytest tests)
├── frontend/                (3 files, no build)
├── deploy/                  (prometheus + grafana provisioning)
├── docker-compose.yml
└── README.md                (landing page, links into docs/)
```
