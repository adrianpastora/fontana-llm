[English](README.md) | Español

![Fontana — orquestando inteligencia gratuita entre proveedores](docs/assets/banner.webp)

# Fontana

by Datanodex

Fontana (antes FreeAI). Los identificadores de la API conservan el prefijo freeai por compatibilidad: alias de modelo (freeai, freeai-auto…), cabeceras X-FreeAI-*, el bloque freeai de la respuesta y las variables de entorno FREEAI_*.

[![tests](https://github.com/adrianpastora/fontana-llm/actions/workflows/tests.yml/badge.svg)](https://github.com/adrianpastora/fontana-llm/actions/workflows/tests.yml)

Las capas gratuitas de Groq, Gemini, NVIDIA NIM, Mistral, OpenRouter y Cohere
te dan cada una entre 10 y 40 peticiones por minuto y entre unas pocas decenas y unos pocos cientos
al día. Fontana
las suma detrás de un único endpoint compatible con OpenAI y enruta cada petición
al mejor proveedor según la estrategia, el margen de límite de peticiones y la salud,
con respaldo (fallback) automático ante fallos. Así tu aplicación obtiene la fiabilidad de una API de pago
al coste de una gratuita.

```
┌──────────┐    ┌──────────────────────┐    ┌──────────────┐
│ your app │───▶│  Fontana orchestrator │───▶│ Groq         │
│ (OpenAI  │    │   • routing          │───▶│ Gemini       │
│  format) │    │   • atomic rate      │───▶│ NVIDIA NIM   │
└──────────┘    │   • fallback chain   │───▶│ OpenRouter   │
                │   • streaming        │───▶│ Mistral      │
                │   • Postgres state   │───▶│ Cohere       │
                └──────────────────────┘    └──────────────┘
                          │
                          ▼
                  ┌───────────────┐
                  │   Postgres    │  ◀── multi-pod safe
                  │ (config + RL) │
                  └───────────────┘
```

## Inicio rápido

Pon Fontana en marcha en local con Docker Compose en tres pasos. Funciona en
Linux, macOS, Windows (WSL2), un VPS, una Raspberry Pi o un servidor doméstico.

**Requisitos:** [Docker](https://docs.docker.com/get-docker/) 24+ con
el plugin Docker Compose v2. Nada más: ni Python, ni Node, ni un
`.env` manual.

**1. Clona el repositorio**

```bash
git clone https://github.com/adrianpastora/fontana-llm.git
cd fontana-llm
```

**2. Arranca todo**

```bash
docker compose up -d --build
```

La primera compilación tarda entre 1 y 2 minutos (imagen de Postgres + imagen del backend +
recursos del frontend). Los arranques posteriores tardan segundos.

**3. Abre la interfaz y crea tu usuario administrador**

Entra en **[http://localhost:8000](http://localhost:8000)** y elige un
nombre de usuario y una contraseña. Ya está: no hay tokens que copiar de los logs ni
ningún archivo `.env` que editar. Postgres escucha solo en `127.0.0.1:5444`; la clave
maestra de cifrado se genera automáticamente y se guarda en
`backend/data/.master_key` en el primer arranque.

Desde el panel, pega la clave de un proveedor (Groq, Gemini, NVIDIA, …), crea
un cliente desde *Clients* y ya tienes un endpoint compatible con OpenAI funcionando:

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer fai_…" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Explain QUIC in one sentence"}]}'
```

Con streaming:

```bash
curl -N -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer fai_…" \
  -d '{"messages":[{"role":"user","content":"Count to 10"}],"stream":true}'
```

Funciona cualquier cliente compatible con OpenAI: apunta su URL base a
`http://localhost:8000/v1` (con `/v1`). Se admiten tanto Chat Completions
(`/v1/chat/completions`) como la más reciente Responses API (`/v1/responses`),
incluida la llamada a funciones (`tools`).

### Comandos útiles

```bash
docker compose logs -f freeai           # tail backend logs
docker compose ps                       # show running containers
docker compose restart freeai           # restart the backend only
docker compose down                     # stop everything (keeps data)
docker compose down -v                  # stop and wipe Postgres + master key
docker compose pull && \
  docker compose up -d --build          # pull base images and rebuild
```

Si quieres exponer Fontana en un dominio público con HTTPS, salta a
[Autoalojar en producción](#autoalojar-en-producción) más abajo.

<details>
<summary><strong>Opciones de arranque avanzadas</strong> (modo paranoico, doctor, .env personalizado)</summary>

Ajustes opcionales para configuraciones no estándar:

- **Contraseña de Postgres personalizada.** Ejecuta `python scripts/ensure_dotenv.py` para
  escribir un `POSTGRES_PASSWORD` aleatorio (y algunos secretos relacionados) en
  `.env` antes del primer `docker compose up`. Es útil si `127.0.0.1:5444`
  no es realmente privado en tu equipo.
- **Modo paranoico en el primer arranque.** Si vas a exponer Fontana directamente a
  internet en su **primer** arranque (una configuración poco habitual pero válida),
  define `FREEAI_REQUIRE_BOOTSTRAP_HEADER=true` en `.env` antes de arrancar.
  El servidor imprimirá entonces la clave maestra y un token de bootstrap de un solo uso
  por la salida estándar, y el formulario de configuración exigirá ambos, lo que evita
  que alguien se haga con el control de pasada durante los segundos o minutos previos
  a que crees tu administrador.
- **Asistente heredado con token de administrador.** `FREEAI_LEGACY_INITIAL_SETUP=true`
  reactiva el antiguo asistente con token de administrador (anterior al flujo con usuario y contraseña).
- **Diagnosticar el modo de arranque.** `python scripts/doctor.py` indica
  en qué modo de arranque está esta instalación y por qué. Es útil si el
  modal de creación del administrador no se parece a lo que esperabas (token de
  administrador heredado en `.env`, clave maestra pendiente, modo paranoico activado,
  etc.).

</details>

## Autoalojar en producción

La misma imagen y el mismo compose, más un proxy inverso que se encarga del HTTPS.
`docker-compose.prod.yml` añade [Caddy](https://caddyserver.com/) por delante y
te da un endpoint HTTPS funcional con certificados de Let's Encrypt en dos comandos:

```bash
# 1. Generate strong secrets and your domain into .env
python scripts/ensure_dotenv.py
echo "FREEAI_DOMAIN=chat.example.com" >> .env
echo "FREEAI_CORS_ORIGINS=https://chat.example.com" >> .env

# 2. Start everything (Postgres + Fontana + Caddy with auto-HTTPS)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

Apunta tu registro DNS A/AAAA al servidor y Caddy solicitará el
certificado en la primera visita. Ya está: sin configuración de nginx, sin cron de certbot
y sin renovaciones manuales.

> **Nota sobre streaming:** si alguna vez pones Fontana detrás de una CDN (Cloudflare,
> Fastly, etc.), asegúrate de que las respuestas SSE no se almacenan en búfer. El plan
> gratuito de Cloudflare almacena en búfer por defecto las respuestas que no son HTML y rompe
> el modo `stream: true`. La configuración con Caddy de arriba hace streaming correctamente
> sin tocar nada. Consulta [docs/OPERATIONS.es.md](docs/OPERATIONS.es.md) para más detalles.

> **`/metrics` no está autenticado**: el endpoint de Prometheus expone
> recuentos de peticiones y latencias (sin datos de usuario), pero no tiene autenticación. La
> configuración de `docker-compose.prod.yml` anterior solo publica Caddy en
> internet, así que `/metrics` se mantiene interno. Si en cambio expones el puerto `8000`
> directamente (por ejemplo, con `0.0.0.0:8000` en el `docker-compose.yml` simple),
> protege `/metrics` tú mismo con un cortafuegos o un proxy.

## Qué hace

- **Enrutado multiproveedor**: adaptadores para Groq, Google Gemini, NVIDIA NIM,
  Mistral, OpenRouter y Cohere, todos detrás de un único endpoint
  compatible con OpenAI.
- **Catálogo con autorreparación**: un modelo retirado pasa al siguiente
  modelo del proveedor, una cuota agotada o una clave incorrecta pasa al siguiente proveedor y
  `scripts/check_catalog.py` señala los modelos obsoletos. Consulta
  [docs/providers/CATALOG.es.md](docs/providers/CATALOG.es.md).
- **Estrategias como datos**: 8 estrategias de enrutado integradas (`auto`, `fastest`,
  `cheapest`, `best_quality`, `coding`, `reasoning`, `vision`, `long_context`)
  más las que crees tú desde la interfaz en tiempo de ejecución.
- **Límite de peticiones atómico**: la reserva se hace dentro de una función
  plpgsql de Postgres, de modo que N pods concurrentes contra el mismo proveedor nunca superan el
  tope. El test `test_concurrent_reservations_respect_limit` lanza 50 sesiones
  contra un límite de 5 y comprueba que exactamente 5 tienen éxito.
- **Gestión de errores tipada**: cada fallo del proveedor se clasifica como `auth`,
  `rate_limited`, `client_error`, `server_error`, `network`, `parsing` o
  `unknown`. Los errores transitorios se reintentan una vez en el mismo sitio; los errores por límite de peticiones pasan
  al respaldo de inmediato sin marcar al proveedor como no saludable; los errores de autenticación
  lo ponen en cuarentena durante 24 h.
- **Streaming con respaldo acotado**: SSE de salida, con respaldo únicamente antes del
  primer byte. Los proveedores compatibles con OpenAI y Gemini lo admiten de forma nativa.
- **Visión multimodal**: envía imágenes mediante bloques de contenido `image_url`
  compatibles con OpenAI. El orquestador detecta las imágenes y enruta a
  proveedores con capacidad de visión (Gemini, OpenRouter). Gemini recibe las imágenes
  traducidas a su formato nativo `inlineData`/`fileData`; OpenRouter recibe
  el formato multimodal estándar de OpenAI. Los proveedores sin visión se
  excluyen automáticamente.
- **Embeddings con respaldo**: `POST /v1/embeddings` (compatible con OpenAI)
  devuelve embeddings de texto a través de Mistral (`mistral-embed`, 1024 dim) o
  Gemini (`text-embedding-004`, 768 dim). Usa el mismo límite de peticiones, la misma cuarentena
  y el mismo flujo de analítica que el chat: los eventos acaban en `usage_events` con
  `strategy = "embedding"`. Consulta [docs/API.es.md § Embeddings](docs/API.es.md#embeddings).
- **Estrategia automática con detección de idioma**: detecta EN/ES/FR/DE/PT a partir de la frecuencia de
  palabras vacías y elige coding/reasoning/vision/long_context/fastest a partir de
  las señales del prompt (incluidos los bloques `image_url` reales), sin
  ninguna llamada a un LLM externo.
- **Autenticación de entrada con modo bootstrap**: el servidor emite sus propias claves
  de API de cliente. Sin ningún cliente creado, `/v1/*` está abierto y el servidor registra una
  advertencia. Tras un `POST /api/clients`, exige una clave bearer.
- **Cifrado en reposo**: las claves de los proveedores se guardan cifradas con Fernet en
  Postgres; la clave maestra sale de `FREEAI_MASTER_KEY` o de un
  archivo autogenerado.
- **Observabilidad incluida**: `structlog` con contextvars de request-id,
  `/metrics` de Prometheus y un panel de Grafana opcional preconfigurado bajo
  el perfil `observability` de docker-compose.
- **Panel de analítica**: el frontend tiene una pestaña de analítica en vivo que lee de
  la tabla `usage_events`, con KPIs, series temporales y desgloses por
  proveedor / estrategia / resultado.
- **272 tests de pytest**: unitarios, de integración, E2E, de streaming, de seguridad
  y de robustez del respaldo (respuestas vacías, filtrado de contenido, tiempo de inactividad
  del stream, circuit breaker, reintentos configurables). Unos pocos tests puros
  se ejecutan sin Docker; el resto levanta un Postgres real mediante
  testcontainers en local, o un contenedor de servicio en CI.
- **Cadena de respaldo robusta**: las respuestas 200-OK vacías, los motivos de finalización
  por filtrado de contenido y los bloqueos del stream activan el respaldo automático al
  siguiente proveedor. Un circuit breaker de ventana deslizante por usuario con
  enfriamiento exponencial evita que un proveedor degradado arrastre
  a todos los usuarios. Consulta [docs/ARCHITECTURE.es.md § 4](docs/ARCHITECTURE.es.md#4-gestión-de-errores).

## Documentación

Este README es solo un índice. La documentación de verdad está en
[docs/](docs/):

| Documento | Qué contiene |
|---|---|
| [docs/ARCHITECTURE.es.md](docs/ARCHITECTURE.es.md) | Capas, flujo de las peticiones, taxonomía de errores, decisiones de diseño |
| [docs/API.es.md](docs/API.es.md) | Referencia completa de endpoints con ejemplos y detalles de autenticación |
| [docs/EMBEDDINGS.es.md](docs/EMBEDDINGS.es.md) | `/v1/embeddings`: tabla de proveedores, regla del mismo modelo, bucle de respaldo, guía para RAG |
| [docs/DECISIONS.es.md](docs/DECISIONS.es.md) | Modelos de decisión de `/typesafe`: proveedores, cadena, equivalencia, calibración, worker |
| [docs/DATABASE.es.md](docs/DATABASE.es.md) | Esquema, migraciones, la función de reserva atómica, consultas útiles |
| [docs/OPERATIONS.es.md](docs/OPERATIONS.es.md) | Despliegue, observabilidad, copia de seguridad y restauración, proxy inverso, resolución de problemas |
| [docs/DEVELOPMENT.es.md](docs/DEVELOPMENT.es.md) | Contribuir, tests, añadir proveedores y estrategias, convenciones del frontend |
| [docs/REVIEW.es.md](docs/REVIEW.es.md) | Estado actual, limitaciones conocidas, decisiones de diseño que merece la pena conservar, backlog |

Si vas a **usar Fontana como cliente**, empieza por [API.es.md](docs/API.es.md).

Si vas a **desplegarlo**, lo tuyo es [OPERATIONS.es.md](docs/OPERATIONS.es.md).

Si vas a **contribuir o ampliarlo**, lee [ARCHITECTURE.es.md](docs/ARCHITECTURE.es.md)
y [DEVELOPMENT.es.md](docs/DEVELOPMENT.es.md), y échale un vistazo a
[REVIEW.es.md](docs/REVIEW.es.md) para saber qué decisiones de diseño
sostienen el proyecto antes de refactorizarlas. Lee también
[CONTRIBUTING.es.md](CONTRIBUTING.es.md) y [SECURITY.es.md](SECURITY.es.md).
Las versiones publicadas se recogen en [CHANGELOG.md](CHANGELOG.md).

## Estado

Fontana está en una versión previa a la 1.0 (`0.12.0`), pero se mantiene activamente y su autor
lo usa en producción. Los cambios incompatibles llegan a `main` entre versiones
menores: consulta [CHANGELOG.md](CHANGELOG.md) antes de actualizar. Aspectos destacados
de lo que incluye hoy:

- **Fiabilidad**: reserva atómica dentro de una función plpgsql de Postgres,
  límite de peticiones por cliente, cuarentena con autorreparación, respaldo robusto ante
  respuestas vacías, filtradas o bloqueadas, y circuit breaker de ventana deslizante por usuario.
- **Rendimiento**: métricas de Prometheus de cardinalidad acotada, consultas de
  ranking en lote (3 por petición en lugar de 2×N), caché TTL de estrategias, contadores
  de límite de peticiones en memoria, streaming con un único commit al final de la petición
  y seguimiento de peticiones en curso por (usuario, proveedor).
- **Enrutado inteligente**: puntuación de latencia basada en EMA, penalización por fiabilidad,
  reparto de carga consciente de la concurrencia, 8 estrategias integradas más las
  definidas por el usuario como datos.
- **Visión multimodal**: los bloques `image_url` de OpenAI se aceptan como URI
  `data:`, se traducen de forma nativa a `inlineData` de Gemini y se enrutan automáticamente
  a proveedores con capacidad de visión.
- **Seguridad por defecto**: token de bootstrap de un solo uso para el asistente de configuración,
  claves de proveedor por usuario cifradas en reposo con Fernet, secreto JWT independiente
  de la clave maestra, topes estrictos de tamaño de cuerpo e imagen, límite de peticiones
  en el inicio de sesión, cuerpos de error saneados, cabeceras de seguridad estrictas y CORS
  restringido por defecto.

El backlog de trabajo futuro pendiente (particionado de tablas, chart de Helm, seguimiento
de costes, caché semántica) está en [docs/REVIEW.es.md](docs/REVIEW.es.md).

## Uso aceptable

Fontana orquesta cuentas de proveedores **que son tuyas**. Tú aportas tus
propias claves de API, una por proveedor, y el orquestador enruta entre
ellas. No comparte claves, no agrupa peticiones de varios usuarios ni intenta
eludir los límites de peticiones o las cuotas de ningún proveedor: cada llamada
al proveedor cuenta contra la cuenta cuya clave se usó.

Eres responsable de cumplir los Términos de Servicio de cada proveedor
(Groq, Google Gemini, NVIDIA, Mistral, OpenRouter, Cohere) en las cuentas
que conectes. Los mantenedores de Fontana no se responsabilizan del
uso que hagas de él.

Fontana no está afiliado a Groq, Google, NVIDIA, Mistral, OpenRouter ni Cohere,
ni cuenta con su aval o patrocinio. Todos los nombres de producto,
logotipos y marcas son propiedad de sus respectivos dueños y
se usan aquí únicamente con fines de identificación.

## Ejecutar los tests

```bash
cd backend
pytest             # full suite (Postgres via testcontainers — needs Docker)

# Already running Postgres? Point pytest at it and skip the testcontainers
# spin-up (this is exactly what CI does):
FREEAI_TEST_DATABASE_URL=postgresql+asyncpg://USER:PASS@HOST:5432/DB pytest

# A few pure unit tests run without any Postgres at all:
pytest tests/test_crypto.py tests/test_auto_strategy.py \
       tests/test_known_models.py tests/test_schema_tool_calls.py
```

El CI es solo manual por diseño: el workflow `tests` se ejecuta contra un contenedor de servicio
de Postgres 16 cuando se lanza desde la pestaña Actions (disciplina de costes durante el
desarrollo activo; el `pytest` local con testcontainers es la fuente de
verdad). Consulta [`.github/workflows/tests.yml`](.github/workflows/tests.yml).

## Licencia

Licencia MIT. Consulta [LICENSE](LICENSE).

---

Mantenido por [Adrian Pastora](https://adrianpastora.dev).
