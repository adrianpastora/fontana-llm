# Modelos de decisión (System One) en FreeAI — diseño

Fecha: 2026-12-14 · Estado: borrador para aprobar

## 1. Qué y por qué

FreeAI ya orquesta modelos de texto gratuitos: cuando uno agota su cuota pasa
al siguiente sin que el cliente lo note. Queremos lo mismo para los **modelos
de decisión** («System One»): APIs que no redactan, sino que reciben un
`state` y unas `questions` tipadas (`noul` sí/no, `choice`, `score`) y
devuelven probabilidades calibradas. El de referencia es **Jev de TypeSafe**,
que CholloCentral ya usa en sombra para decidir interés, categoría y cupones.

Problema: Jev no tiene capa gratuita, y cada modelo de decisión expresa sus
probabilidades a su manera. Un 0,55 de Clef no significa lo mismo que un 0,55
de Jev, así que cambiar de modelo a ciegas rompe los umbrales que el cliente
calibró (en CholloCentral: interés 0,4, impulso 0,35).

Por eso FreeAI hará tres cosas:

1. **Servir decisiones con el formato de TypeSafe**, para que un cliente de
   Jev (el SDK oficial o `typesafe_client.py` de CholloCentral) apunte a
   FreeAI cambiando solo la URL base y la clave.
2. **Repartir entre proveedores** (Cloudflare Clef, Liquid d1, OpenRouter,
   Perplexity Decider y TypeSafe directo) con las mismas cuotas, reintentos,
   cuarentena y métricas que el texto.
3. **Normalizar con una equivalencia**: aprende, para cada pregunta, cómo se
   traducen las probabilidades de cada modelo suplente a la escala del modelo
   principal, y solo usa de suplente un modelo **aprobado** para esa pregunta.
   La respuesta llega ya convertida, así que el cliente no cambia sus cortes.

Todo se gestiona y se explica en el panel, y las claves gratuitas se dan de
alta con el mismo asistente que los proveedores de texto.

## 2. Objetivos, lo que no entra y lo que sería un fracaso

**Objetivos**
- `POST /typesafe/v1/systemone` con el mismo formato que TypeSafe (petición,
  respuesta y errores), y `GET /typesafe/v1/models`.
- Adaptadores para Cloudflare Clef, Liquid d1, OpenRouter (con la clave que el
  usuario ya tiene), Perplexity Decider y TypeSafe.
- Cadena de modelos por usuario, con un **principal** y suplentes en orden.
- Calibración por pregunta: muestras en sombra automática (por defecto) y por
  lotes bajo demanda. Equivalencia versionada y aprobación manual.
- Pestaña **Decisiones** en el panel: proveedores, cadena, preguntas, estado
  de calibración, curva de equivalencia, aprobar o suspender, ajustes de
  sombra y una explicación de qué es todo esto.
- Asistente de alta para cada proveedor de decisión nuevo, incluido Cloudflare,
  que pide dos datos.
- Métricas y coste en `usage_events`, separando el tráfico real del de sombra.
- Robusto y escalable: cola en Postgres, uno o varios workers, nada se pierde
  si el contenedor se reinicia.

**Lo que no entra (v1)**
- Normalizar tipos que no sean `noul`, `choice` o `score` (`box`, `spans`,
  `locate`, `text`…) ni peticiones con imágenes o audio. Esas peticiones van
  **solo al principal**, sin suplente y sin convertir. Si falla, se devuelve
  el error.
- El endpoint nativo de Vercel (`/v1/decisions`, con otro formato).
- Los cambios en CholloCentral (apuntar a FreeAI, calibrar sus preguntas).
  Se harán después con esto ya desplegado.
- Etiquetado humano de la verdad. La equivalencia imita al principal; no
  mide si el principal acierta.

**Sería un fracaso aunque funcione**
- Que se devuelva una probabilidad convertida con una equivalencia que no
  corresponde a la pregunta (texto cambiado, otro principal, otro tipo).
- Que un suplente sin aprobar conteste en silencio.
- Que la sombra se coma la cuota gratuita que necesita el tráfico real.
- Que el cliente no pueda saber qué modelo contestó ni si el valor está
  convertido.
- Que los estados (`state`) de los clientes se queden guardados más de lo
  necesario.

## 3. Restricciones del proyecto

- FastAPI + SQLAlchemy async + Postgres 16. Sin Redis. Un contenedor `freeai`
  en docker-compose, con Prometheus y Grafana. Se despliega con pull y en
  `main` (sin ramas).
- Multiusuario: las claves de proveedor son **por usuario**
  (`user_providers.api_key_encrypted`, un solo campo cifrado). Los límites del
  catálogo se pueden sobrescribir por usuario.
- Los proveedores del catálogo están en `backend/app/providers/catalog.py`
  (`CATALOG_VERSION`, `scripts/check_catalog.py`). Las guías de alta están en
  `PROVIDER_GUIDES` de `frontend/app.js`.
- El precedente es la sección de embeddings: `routers/embeddings.py` hace
  reservar → intentar → confirmar con `RateRepository`, cuarentena con
  `quarantine_seconds_for` y `UsageEvent` con su propio `strategy`. Las
  decisiones siguen el mismo patrón.
- `GET /v1/models` ya está ocupado por el formato OpenAI, así que la parte
  compatible con TypeSafe va bajo el prefijo `/typesafe` (igual que Vercel:
  `ai-gateway.vercel.sh/typesafe/v1/systemone`). La URL base del SDK sería
  `https://<freeai>/typesafe`.
- No hay numpy ni scipy. El ajuste de la equivalencia se escribe en Python
  puro, sin dependencias nuevas.
- Migraciones Alembic a partir de la `0023`.
- Los tests no van en CI (decisión del usuario); se ejecutan en local.

## 4. Enfoques considerados

1. **Todo dentro de la API, sin cola** (sombra con `asyncio.create_task`,
   ajuste en memoria). Es lo más simple, pero si el contenedor se reinicia se
   pierden los trabajos a medias, y la calibración compite con las peticiones
   reales. **Descartado.**
2. **Cola en Postgres más worker.** Los trabajos van en una tabla y se
   recogen con `FOR UPDATE SKIP LOCKED`. Un ajuste periódico guarda
   equivalencias versionadas. El worker arranca dentro de la API por defecto
   y se puede sacar a su propio contenedor con la misma imagen. No añade
   infraestructura y escala con varios workers. **Elegido.**
3. **Redis más arq.** Es una cola estándar con reintentos, pero añade un
   servicio, otra copia de estado y más vigilancia. Solo compensaría con un
   volumen que FreeAI no tiene (miles de decisiones al día caben de sobra en
   Postgres). **Descartado.**

Decisiones del usuario: la equivalencia vive en FreeAI y se aplica sola al
cambiar de modelo. La sombra es la forma normal de calibrar, con un porcentaje
ajustable, y el lote bajo demanda es un extra. Tiene que verse y explicarse en
el panel. Tiene que ser robusto, escalable y bien estructurado; el cómo me lo
deja a mí.

## 5. Diseño

### 5.1 Piezas

```
backend/app/decisions/
  schema.py        modelos pydantic: petición y respuesta TypeSafe + interno
  fingerprint.py   huella canónica de cada pregunta
  capabilities.py  matriz de capacidades por modelo
  router_core.py   bucle reservar → intentar → convertir → confirmar
  calibration.py   ajuste isotónico (PAV), aplicar, métricas
  shadow.py        decide si una petición se copia en sombra y la encola
  jobs.py          cola en Postgres (encolar, reclamar, reintentar, dead-letter)
  worker.py        bucle del worker (inline o `python -m app.decisions.worker`)
backend/app/providers/
  base.py          + BaseProvider.decide(req, model, client) -> DecisionResult
                   + supports_decisions = False
  cloudflare_provider.py   nuevo (solo decisiones)
  liquid_provider.py       nuevo (solo decisiones)
  perplexity_provider.py   nuevo (solo decisiones)
  typesafe_provider.py     nuevo (solo decisiones)
  openrouter_provider.py   + decide() con /api/v1/systemone
backend/app/routers/
  decisions.py         /typesafe/v1/systemone, /typesafe/v1/models
  decisions_admin.py   /api/decisions/* para el panel
frontend/
  decisions.js         pestaña Decisiones (módulo aparte; app.js ya pasa de 2.700 líneas)
```

### 5.2 Formato de entrada y salida

**Referencia del formato.** El contrato es el de la documentación oficial de
TypeSafe: <https://docs.typesafe.ai/api/system-one.md>, `errors.md`,
`list-models.md`, los tipos de respuesta del SDK de Python
(`docs.typesafe.ai/sdk/python/api/types/responses.md`) y el OpenAPI en
<https://api.typesafe.ai/openapi.json>. **El primer paso de la fase 1** es
descargar ese OpenAPI, guardarlo en `backend/tests/fixtures/typesafe/`
(fechado) y generar a partir de él los modelos de `schema.py` y los ejemplos
de los tests. Si el SDK oficial está publicado, va en `requirements-dev.txt`
como oráculo; si no, el oráculo es el OpenAPI guardado. El cliente de
CholloCentral (`app/services/ai/typesafe_client.py`, en el repositorio de
CholloCentral, no en este) sirve de segundo ejemplo real de uso.

**Petición.** El mismo cuerpo que TypeSafe: `model`, `state` (string, objeto
o array), `questions` (`{id: {type, instructions, criteria}}`) y `assets`
opcional. Autenticación con la clave de cliente de FreeAI (`Bearer fai_…`),
como en `/v1/*`.

El campo `model` decide el principal:
- `freeai` o `freeai-decide` (o vacío): el principal que el usuario configuró
  en el panel.
- Un id concreto (`jev-1.14`, `typesafe/jev-1.14`, `cloudflare/clef-flash`):
  ese es el principal para esta petición. Los alias de TypeSafe
  (`jev-latest`) se mapean al principal Jev del usuario, para que el SDK
  funcione sin tocar nada.

Controles opcionales, sin romper la compatibilidad, en la cabecera
`X-FreeAI-Decision` o en un campo `freeai` del cuerpo que se quita antes de
reenviar:
- `normalize` (por defecto `true`).
- `fallback`: `approved` (por defecto), `none` o `any`. `any` deja contestar
  a suplentes sin aprobar, sin convertir, y marcado como tal.
- `profile`: nombre libre para agrupar preguntas en el panel (por ejemplo
  `producto-v2`).

**Respuesta.** El mismo formato que TypeSafe (`model`, `answers`, `usage`),
más un bloque `freeai` que los clientes que no lo conocen ignoran:

```json
{
  "model": "clef-flash",
  "answers": {"interes": {"type": "noul", "noul": 0.47}},
  "usage": {"input_tokens": 850, "output_tokens": 0},
  "freeai": {
    "provider": "cloudflare",
    "reference_model": "typesafe/jev-1.14",
    "normalized": true,
    "fallback_position": 2,
    "maps": {"interes": {"version": 7, "fingerprint": "q_3f9a…"}},
    "raw_answers": {"interes": {"type": "noul", "noul": 0.55}}
  }
}
```

Lo mismo va también en cabeceras (`X-FreeAI-Provider`, `X-FreeAI-Model`,
`X-FreeAI-Normalized`), para clientes que descartan los campos que no conocen.
El campo `model` de primer nivel es el que contestó de verdad, nunca el que
se pidió.

**Errores.** Mismo formato que TypeSafe: 400 y 422 con `detail`, y 401, 413,
429, 529. Si todos los candidatos fallan, 503 con `detail` que incluye
`attempts` (como en embeddings). Los 429 llevan `Retry-After` cuando FreeAI
lo sabe.

### 5.3 Huella de cada pregunta

Una equivalencia solo vale para la pregunta con la que se ajustó.
`fingerprint = sha256(JSON canónico de {type, instructions, criteria})`, donde
canónico significa claves ordenadas, espacios normalizados y, para `choice`,
las opciones ordenadas. **No entra el `id`**: la misma pregunta con otro id es
la misma pregunta, y dos preguntas distintas con el mismo id no lo son.

Si cambia el texto, cambia la huella. Esa pregunta pasa a ser nueva, sin
calibrar, y sin suplentes hasta volver a aprobarlos. El panel enlaza la
huella nueva con la anterior del mismo `id` y `profile` («esta pregunta ha
cambiado»), y deja copiar la aprobación solo como punto de partida en sombra,
nunca como aprobación directa.

### 5.4 Elegir quién contesta

Para cada petición:
1. **Clasificar.** Si todas las preguntas son `noul`, `choice` o `score` y
   no hay `assets` ni imágenes, la petición se puede normalizar. Si no, solo
   va al principal (ver 2, lo que no entra).
2. **Candidatos.** El principal y luego los suplentes de la cadena del
   usuario. Un suplente solo entra si, para **todas** las preguntas de la
   petición, tiene una equivalencia aprobada y vigente (con la regla de
   `fallback`). Una respuesta sale entera de un solo modelo; nunca se mezclan
   preguntas de modelos distintos.
3. **Capacidades.** Se descarta antes de enviar cualquier candidato que no
   admita la petición: número de preguntas (Clef hasta 64, Liquid hasta 128),
   tipos o tamaño. La matriz está en `capabilities.py`, alimentada por el
   catálogo.
4. **Bucle.** Por cada candidato: reservar cuota → `decide()` → si hay error,
   cuarentena y siguiente (`CLIENT_ERROR` corta, como en embeddings) → si
   sale bien, convertir con las equivalencias y confirmar.
5. **Sombra.** Si contestó el **principal**, `shadow.py` decide si se encola
   una copia para los suplentes (ver 5.6).

**Qué es «un modelo».** Un modelo es el modelo subyacente con su versión
(`jev-1.14`, `clef-flash`, `d1.2`), no la ruta. Jev por TypeSafe y
`typesafe/jev-1.14` por OpenRouter son **el mismo modelo**: pueden sustituirse
entre sí sin equivalencia ni aprobación, y en la respuesta solo cambia
`freeai.provider`. Las tablas guardan el id canónico del modelo
(`reference_model` y `candidate_model`) y el catálogo mapea cada ruta a su id
canónico. Cambiar solo la ruta del principal no invalida nada; cambiar el
modelo (o su versión, por ejemplo de `jev-1.13` a `jev-1.14`) sí.

### 5.5 La equivalencia

**Muestras.** Una muestra es una pareja `(respuesta del principal, respuesta
del suplente)` para la misma huella y el mismo `state`. Solo se guardan las
respuestas (las probabilidades), no el `state`.

**Ajuste.** Regresión isotónica (algoritmo PAV, en Python puro) por pregunta,
pareja de modelos y opción:
- `noul`: se ajusta `g(p_suplente) → p_principal`, una curva monótona
  creciente.
- `choice`: una curva por opción sobre su probabilidad. Al aplicarlas se
  reescala para que sumen 1, y `choice` y `confidence` salen de las
  probabilidades convertidas.
- `score`: igual que `choice` sobre la probabilidad de cada nivel. Luego
  `score` se recalcula como valor esperado, `confidence` como la probabilidad
  del nivel más probable, y `legend` no cambia.

La curva se guarda como puntos de corte (JSON) y se aplica con interpolación
lineal entre ellos, recortada a [0,1]. Es monótona por construcción, así que
conserva el orden: si el suplente veía A más probable que B, después de
convertir lo sigue viendo.

**Métricas** por versión, sobre muestras que no se usaron para ajustar (20 %
reservado):
- `n`: muestras.
- `agreement`: en `noul`, porcentaje de veces que principal y suplente
  convertido quedan al mismo lado de 0,5 y también de los cortes que el
  usuario declare para esa pregunta en el panel (opcional; por ejemplo 0,4).
  En `choice` y `score`, porcentaje de veces que coincide la opción ganadora.
- `mae`: error medio absoluto después de convertir.
- `rank_corr`: correlación de Spearman antes de convertir. Si es baja, el
  suplente ordena distinto y ninguna curva lo arregla.

**Requisitos para poder aprobar** (ajustables por usuario): `n ≥ 200`,
`rank_corr ≥ 0,8` y `agreement ≥ 85 %`. Por debajo, el botón «aprobar» sale
desactivado y se explica qué falta.

**Versiones y vigencia.**
- Cada ajuste crea una versión nueva en `decision_maps`. La aprobación es de
  la pareja (huella, suplente, principal) y queda ligada a la versión
  aprobada.
- Las versiones nuevas se aplican solas solo si siguen cumpliendo los
  requisitos y no empeoran más de un margen (`agreement` cae menos de 3
  puntos). Si no, la aprobación pasa a **suspendida**: el suplente deja de
  usarse, sale un aviso en el panel y hay que revisarla.
- Cambiar el principal de la cadena deja todas las equivalencias del
  principal anterior sin vigencia. La calibración vuelve a empezar en
  sombra, y el panel lo avisa antes de confirmar el cambio.

### 5.6 Sombra y lotes (cola en Postgres)

**Cuándo se encola una sombra.** Después de una respuesta buena del
principal, con probabilidad `shadow_rate` (por defecto 10 %, ajustable por
usuario). Se encola un trabajo con el `state` y las preguntas, para los
suplentes que todavía necesitan muestras de alguna de esas huellas:
- **Fase de aprendizaje:** mientras una pareja tenga `n < shadow_target`
  (por defecto 500), se muestrea al `shadow_rate`.
- **Mantenimiento:** con la pareja ya calibrada, al 1 % para detectar
  derivas.

**Prioridad del tráfico real.** Hoy `RateRepository.try_reserve` llama a la
función SQL `freeai_try_reserve` (migraciones 0007 y 0014), que solo mira
RPM y RPD. Para que la reserva de sombra sea atómica hay que añadir una
migración con una función nueva, `freeai_try_reserve_shadow`, que concede
solo si después queda la reserva para el tráfico real. No basta con un
argumento en Python. Por defecto la sombra puede usar como mucho el
50 % de lo que quede de RPD o del presupuesto diario, y nunca reserva si el
proveedor está en cuarentena. Además hay un tope diario de sombra por
proveedor. Si no hay cuota, el trabajo se aplaza (`run_after`), no se pierde.

**Lotes bajo demanda.** `POST /api/decisions/calibration/batches` con JSONL
(`{state, questions}` por línea, máximo 1.000). Cada línea va al principal y
a todos los suplentes elegidos, con las mismas reglas de cuota y prioridad.
El panel muestra el progreso.

**La cola.** Una tabla `decision_jobs` con estos campos:
- `kind`: shadow o batch_item.
- `payload`: JSONB con `state` y preguntas.
- `status`: queued, running, done, failed o dead.
- `attempts`, `run_after`, `locked_until` y `worker_id`.

Funcionamiento:
- Para reclamar trabajo: `SELECT … WHERE status='queued' AND run_after<=now()
  ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT n`.
- Los trabajos `running` con `locked_until` vencido vuelven a la cola, así
  que la caída de un worker no deja nada colgado.
- Los reintentos usan espera exponencial; a los 5 intentos el trabajo pasa a
  `dead` y se ve en el panel.
- **Al terminar se borra el `payload`** (el `state` no se queda guardado), y
  la purga periódica elimina las filas cerradas con más de 7 días.

**El worker.** `FREEAI_DECISION_WORKER=inline|off` (por defecto `inline`):
- `inline` arranca el bucle dentro de la API desde `lifecycle.py`, como la
  purga.
- Para escalar se pone `off` en la API y se añade un servicio
  `freeai-worker` en docker-compose con la misma imagen y el comando
  `python -m app.decisions.worker`. Se pueden lanzar varios.

El ajuste de equivalencias es otro trabajo de la cola (`kind=refit`). Se
programa por pareja cuando llegan 50 muestras nuevas, o cada hora si hay
alguna, y el índice único sobre la pareja garantiza que no haya dos a la vez.

### 5.7 Tablas nuevas (migraciones 0023+)

- `decision_questions` con `user_id`, `fingerprint`, `type`, `last_id`,
  `profile`, `instructions` (texto), `criteria` (JSONB), `cut_points`
  (JSONB, opcional, los declara el usuario), `first_seen`, `last_seen`,
  `request_count` y `superseded_by`.
- `decision_samples` con `id`, `user_id`, `fingerprint`, `reference_model`,
  `candidate_model`, `ref_answer` y `cand_answer` (JSONB), `source`
  (shadow/batch), `holdout` (bool) y `created_at`. La retención guarda las
  últimas 5.000 por pareja (purga periódica).
- `decision_maps` con `id`, `user_id`, `fingerprint`, `reference_model`,
  `candidate_model`, `version`, `knots` (JSONB), `metrics` (JSONB),
  `n_samples` y `created_at`.
- `decision_approvals` con `user_id`, `fingerprint`, `reference_model`,
  `candidate_model`, `state` (approved/suspended/revoked), `map_version`,
  `reason`, `updated_by` y `updated_at`.
- `decision_jobs`, descrita en 5.6.
- `decision_settings`, una **tabla nueva** por usuario (no existe ninguna
  tabla de ajustes por usuario; solo `users` y la fila única `app_config`):
  `chain` (lista ordenada; el primero es
  el principal), `shadow_rate`, `shadow_target`, `shadow_max_share` y los
  requisitos de aprobación.
- `user_providers`: se añade la columna `extra_encrypted` (Text, JSON
  cifrado) para datos extra de credenciales. Cloudflare guarda ahí
  `account_id`. Así la clave sigue en su campo y la tarjeta del proveedor
  funciona igual para los demás. Esto no es solo una columna:
  `BaseProvider.__init__(api_key, default_model)` gana un argumento
  `extra: dict | None`, y hay que pasarlo por los DTO de `config_repo` y
  `user_provider_repo`, por `_build_provider` y por `routers/me_providers.py`
  (guardar, enmascarar y devolver).
- **Cuotas separadas por tipo.** `rate_events` y `provider_stats` llevan una
  columna nueva, `kind` (`chat` por defecto, `decision`), que forma parte de
  la clave de los contadores. Así las decisiones por OpenRouter (modelos de
  pago, sin `:free`) no gastan las 50 peticiones diarias de los modelos
  `:free` de chat, y la cuarentena de uno no para al otro. Para los
  proveedores que solo hacen decisiones, la columna vale siempre `decision`.
- **Filas de proveedor.** `user_providers.provider_name` es una clave ajena a
  `providers.name`, así que los proveedores nuevos se crean con
  `sync_catalog` subiendo `CATALOG_VERSION`. No hace falta migración de datos
  para ellos.

### 5.8 Proveedores y catálogo

- `CatalogModel` gana la capacidad `"decision"` y un campo `decision`
  (opcional) con: tipos admitidos, `max_questions`, si admite imágenes y el
  coste en unidades del proveedor por millón de tokens. Esto alimenta
  `capabilities.py` y el precio en `model_prices` (entrada; salida 0).
- `CatalogProvider` gana `kinds` (`("chat",)`, `("decision",)` o ambos) para
  que la pestaña de Proveedores muestre solo los de texto y la de Decisiones
  los suyos. OpenRouter es de los dos tipos y usa la misma clave.
- Proveedores nuevos en el catálogo. Los límites se comprueban contra la
  documentación oficial antes de cerrar y se ejecuta `check_catalog.py`:

| proveedor | modelos (por orden) | capa gratuita | cómo cuenta la cuota |
|---|---|---|---|
| `cloudflare` | `clef-flash`, `clef` | 10.000 Neurons al día, sin tarjeta | presupuesto diario en Neurons (clef-flash ≈ 3.455 por millón de tokens, clef ≈ 21.818) |
| `liquid` | `d1.2`, `d1.3`, `d1.3-ultra` | 2 $ de crédito una vez | por clave; límites en la consola |
| `perplexity` | `pplx-decider-flash-v1.3`, `pplx-decider-v1.3` | ninguna (≈ 0,02 $ por millón) | 10 peticiones por segundo por organización |
| `typesafe` | `jev-1.14` | ninguna (0,042 $ por millón, prepago) | por clave |
| `openrouter` | `typesafe/jev-1.14`, `cloudflare/clef-flash`, `liquid/d1.2`, `inception/mercury-decide` | ninguna comprobada para decisiones | la misma cuota que ya tiene |

- **Presupuesto en unidades.** Cloudflare cuenta en Neurons compartidos entre
  modelos y los reinicia a las 00:00 UTC. Hoy `tpd_limit` solo se comprueba
  como filtro previo no atómico (`orchestrator.py:455`; embeddings no lo
  mira), y `tokens_today` es una ventana de 24 h, no el día natural. Por eso
  no se reutiliza:
  - Hay una tabla nueva, `provider_budget_usage(user_id, provider_name,
    day_utc, units)`, y una función SQL atómica,
    `freeai_try_reserve_budget(user, provider, units_estimadas, límite)`, que
    reserva por adelantado con la estimación y ajusta al real al confirmar.
    El día es natural en UTC.
  - `CatalogProvider` gana `daily_budget_units`. Cada modelo de decisión
    declara `units_per_million_input` (clef-flash 3.455, clef 21.818).
  - Si Cloudflare no devuelve `usage`, los tokens se estiman por la longitud
    del texto (unos 4 caracteres por token) y se marcan como estimados.
- **Coste en dinero y en unidades.** `usage_events.cost_usd` sigue en USD. Los
  modelos que caben en una capa gratuita (Cloudflare dentro de los 10.000
  Neurons) tienen precio 0 en `model_prices`, igual que los `:free` de
  OpenRouter hoy. Una columna nueva, `usage_events.budget_units`, guarda los
  Neurons gastados, que es lo que muestra el panel como «cuota de hoy». Liquid
  se registra a su precio de lista: el crédito de 2 $ es un saldo de la
  cuenta y no un presupuesto diario, así que en el panel aparece solo como
  nota («incluye 2 $ de crédito al darse de alta»).
- **Proveedores de pago (decidido por el usuario: entran, marcados).**
  `CatalogProvider` gana `paid: bool` (y `CatalogModel` lo hereda o lo
  sobrescribe). Son de pago `typesafe`, `perplexity`, `liquid` una vez gastado
  el crédito y las rutas de decisión de OpenRouter. Reglas:
  - Nunca entran solos en la cadena: solo si el usuario los elige como
    principal o como suplente. En la tarjeta y en la cadena llevan la marca
    «de pago» con su precio por millón.
  - El tráfico real que el usuario manda a un modelo de pago elegido por él
    sí se atiende siempre.
  - La sombra y los lotes solo gastan en un modelo de pago si el usuario ha
    puesto un **tope mensual en USD** en el panel (`decision_settings.
    paid_calibration_cap_usd`, por defecto 0 = nunca). El gasto se cuenta con
    `cost_usd` del mes natural UTC; al llegar al tope, los trabajos de ese
    proveedor se aplazan al mes siguiente y el panel lo avisa.
  - Esto no contradice la retirada de Cerebras y HuggingFace: aquellos eran
    proveedores de chat sin capa gratuita que entraban en la cadena
    automática; estos solo se usan si el usuario los pide.
- **Adaptadores.**
  - TypeSafe y OpenRouter `/api/v1/systemone`: se reenvía el cuerpo casi tal
    cual.
  - Liquid: `assets` pasa a `images` y se manda a su ruta.
  - Perplexity: cambia la ruta (`/v1/decisions`).
  - Cloudflare: envoltorio `/client/v4/accounts/{account_id}/ai/run/@cf/cloudflare/<modelo>`
    y su formato de respuesta.

  Todos devuelven un `DecisionResult` interno con `answers` normalizadas al
  formato de TypeSafe, `usage`, `request_id` y `raw`. Los errores se pasan a
  `ErrorKind` como en el resto.

### 5.9 Panel

**Asistente de alta.** Hay entradas nuevas en `PROVIDER_GUIDES` para
Cloudflare, Liquid, Perplexity y TypeSafe, con enlace de registro, pasos y
capa gratuita sacada del catálogo. El asistente y la tarjeta admiten
**campos extra** declarados por la guía. Cloudflare pide `Account ID` y un
token creado con la plantilla «Workers AI», con enlace directo a esa
plantilla. Al guardar se hace una **prueba real** (una pregunta `noul`
mínima) y se muestra el resultado («clave válida, modelo clef-flash
responde»). Para OpenRouter, si ya hay clave, la tarjeta de Decisiones dice
«usa la clave de OpenRouter que ya tienes».

**Pestaña Decisiones** (`decisions.js`):
- **Proveedores**: tarjetas como las de texto, pero solo los de decisión. Cada
  una muestra la cuota de hoy, de la que se ve qué parte se fue a sombra.
- **Cadena**: lista ordenable. El primero es el principal y lleva la marca
  «principal».
- **Preguntas**: tabla con huella, último id, perfil, peticiones, tipo y, por
  cada suplente, su estado (sin datos / calibrando n/200 / listo para aprobar
  / aprobado vN / suspendido), con las métricas.
- **Detalle de una pareja**: la curva de equivalencia (eje X suplente, eje Y
  principal, puntos de muestra y la curva ajustada, con `charts.js`), las
  métricas por versión, los botones aprobar, suspender y revocar, y los cortes
  de la pregunta para calcular la coincidencia.
- **Sombra y lotes**: porcentaje, objetivo de muestras, parte máxima de
  cuota, subir un lote JSONL y ver su progreso, y trabajos atascados o
  `dead`.
- **«¿Qué es esto?»**: un texto corto y siempre visible arriba que explica
  qué es un modelo de decisión, por qué cada modelo tiene su escala, qué hace
  la equivalencia y por qué solo se usa un suplente aprobado. Es un ejemplo
  con números, no teoría:

  > Jev dice 0,40 y Clef dice 0,55 para la misma oferta. Después de ver 412
  > casos, FreeAI sabe que el 0,55 de Clef equivale al 0,40 de Jev. Cuando
  > Jev se queda sin cuota, contesta Clef y tú recibes 0,40, con la marca
  > «convertido».

**Analítica.** El tráfico real va con `strategy="decision"` y la sombra con
`strategy="decision_shadow"`. Se ve en la pestaña de analítica con coste por
proveedor y modelo. Métricas Prometheus: peticiones, suplentes usados,
conversiones aplicadas, trabajos en cola, trabajos `dead` y antigüedad del
trabajo más viejo.

### 5.10 API del panel (`/api/decisions/*`, autenticación del panel)

- `GET  /settings` y `PUT /settings`: cadena, sombra y requisitos.
- `GET  /questions` y `GET /questions/{fp}`: con estado por suplente.
- `GET  /pairs/{fp}/{candidate}`: versiones, métricas, curva y una muestra
  de puntos.
- `POST /pairs/{fp}/{candidate}/approve` (opcionalmente con la versión),
  `POST /suspend` y `POST /revoke`.
- `PUT  /questions/{fp}/cut-points`.
- `POST /calibration/batches`, `GET /calibration/batches/{id}`.
- `GET  /jobs?status=dead`, `POST /jobs/{id}/retry`.
- `POST /providers/{name}/test`: la prueba real del asistente.

### 5.11 Pruebas (en local)

- **PAV.** Ajuste con casos conocidos (monótona, constante, empates), aplicar
  con interpolación y recorte, y reescalado de `choice`.
- **Huella.** Mismo texto con otro id da la misma huella; cambiar una opción
  o el orden de las opciones da lo esperado.
- **Router.** Un suplente sin aprobar no contesta. Uno aprobado para 2 de 3
  preguntas tampoco. `CLIENT_ERROR` corta. Una petición con imágenes solo va
  al principal. La respuesta lleva siempre el bloque `freeai` y las
  cabeceras.
- **Cola.** Dos workers no reclaman el mismo trabajo. Un trabajo con el
  bloqueo vencido vuelve a la cola. Al quinto intento pasa a `dead`. El
  `payload` se borra al terminar.
- **Cuota.** La sombra no reserva por debajo de la reserva del tráfico real,
  ni si el proveedor está en cuarentena.
- **Vigencia.** Una versión nueva peor suspende la aprobación. Cambiar el
  principal la invalida.
- **Compatibilidad.** El SDK oficial de TypeSafe (en `requirements-dev.txt`,
  como el de OpenAI) contra `/typesafe` con un proveedor falso: petición,
  respuesta y errores.
- **Adaptadores.** Respuestas grabadas de cada proveedor (fixtures). Además,
  un guion manual `scripts/check_decision_providers.py` hace una llamada real
  a cada proveedor con clave, para comprobar límites, `usage` y cabeceras
  antes de dar por buenos los números del catálogo.

### 5.12 Despliegue por fases

Todo se hace en `main`, y cada fase se puede desplegar sola sin cambiar nada
de lo que ya existe:

1. Adaptadores, catálogo, `/typesafe/v1/*` sin suplentes ni conversión, y el
   asistente de alta. Ya sirve como pasarela con métricas.
2. La cola, el worker, la sombra y las muestras.
3. El ajuste, las versiones, las aprobaciones y la conversión en el router.
4. La pestaña Decisiones completa con la explicación, y los lotes.
5. Documentación: `docs/DECISIONS.md` (como `EMBEDDINGS.md`), y referencias
   en `API.md`, `ARCHITECTURE.md`, `DATABASE.md` y `OPERATIONS.md`.

## 6. Decisiones mías (revisables)

- Prefijo `/typesafe` en lugar de `/v1/systemone` suelto, porque `/v1/models`
  ya está ocupado y el SDK necesita los dos con la misma URL base.
- La huella no incluye el `id` de la pregunta.
- Regresión isotónica por opción, en Python puro, con 20 % de muestras
  reservadas para medir.
- Requisitos para aprobar: 200 muestras, Spearman ≥ 0,8 y coincidencia
  ≥ 85 %. Sombra al 10 %, objetivo de 500, mantenimiento al 1 %, y la sombra
  usa como mucho el 50 % de la cuota que quede.
- Una respuesta entera sale de un solo modelo.
- No se guarda el `state`: se borra del trabajo al terminar.
- Worker `inline` por defecto; contenedor aparte cuando haga falta.
- `extra_encrypted` en `user_providers` para el `account_id` de Cloudflare.
- Frontend en un módulo aparte, `decisions.js`.
- «Modelo» es el modelo subyacente: dos rutas al mismo modelo se sustituyen
  sin equivalencia.
- Cuotas de chat y de decisiones separadas por `kind` en los contadores.
- Coste en USD con precio 0 dentro de la capa gratuita, y Neurons aparte en
  `budget_units`. El presupuesto diario se reserva de forma atómica por día
  natural UTC.
- Proveedores de pago: marca `paid`, nunca automáticos, y la calibración solo
  gasta con un tope mensual en USD que empieza en 0 (elegido por el usuario;
  el tope por defecto es decisión mía).

## 7. Lo que queda al constructor

- Nombres exactos de clases y funciones, y el reparto fino de los módulos.
- El formato exacto de la curva en JSON y el número de puntos.
- El diseño visual de la pestaña dentro del estilo actual del panel.
- Cómo se dibuja la curva en `charts.js`.
- La espera exponencial exacta y el tamaño de lote del worker.
