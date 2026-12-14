# Modelos de decisión (System One): plan de implementación

> **Para agentes:** SUB-SKILL OBLIGATORIA: usa superpowers:subagent-driven-development (recomendada) o superpowers:executing-plans para ejecutar este plan tarea a tarea. Los pasos llevan casillas (`- [ ]`) para seguir el avance.

**Objetivo:** FreeAI sirve decisiones con el formato de TypeSafe en `/typesafe/v1/*`, las reparte entre proveedores de decisión con cuotas propias, aprende en sombra una equivalencia por pregunta y la aplica sola cuando contesta un suplente aprobado. Todo se ve y se explica en una pestaña nueva del panel.

**Arquitectura:**
- Un paquete nuevo, `backend/app/decisions/`, contiene el esquema, la huella, las capacidades, el router, la calibración, la sombra, la cola y el worker.
- Los adaptadores de decisión van en `app/providers/` con un registro propio, `DECISION_REGISTRY`, separado de `PROVIDER_REGISTRY`, para que el orquestador de chat nunca los elija.
- El trabajo en segundo plano usa una cola en Postgres (`FOR UPDATE SKIP LOCKED`) y un worker que va dentro de la API o en un contenedor aparte.
- Las cuotas reutilizan `freeai_try_reserve` con una columna `kind`. Se añaden un presupuesto diario atómico en unidades y una reserva de sombra que deja sitio al tráfico real.

**Stack:** FastAPI, SQLAlchemy async, Postgres 16, Alembic, httpx, pydantic v2, pytest + testcontainers + respx. El frontend es JS sin framework (`frontend/*.js`). No hay dependencias nuevas de ejecución.

**Diseño:** [docs/superpowers/specs/2026-12-14-decision-models-design.md](../specs/2026-12-14-decision-models-design.md). Lee el diseño entero antes de empezar. Este plan cita sus secciones como §N.

## Restricciones globales

- Todo en `main`, sin ramas ni worktrees. Un commit por tarea.
- No se añaden tests a CI. Se ejecutan en local: `cd backend && python -m pytest tests/<archivo> -v` (necesita Docker para testcontainers, o `FREEAI_TEST_DATABASE_URL`).
- Las migraciones empiezan en `0023` (`down_revision="0022"`). Cada tabla nueva se añade a la lista de TRUNCATE de `backend/tests/conftest.py`.
- No hay numpy ni scipy. El ajuste es Python puro.
- `GET /v1/models` ya existe: la API compatible va bajo el prefijo `/typesafe`.
- Requisitos para aprobar: `n ≥ 200`, `rank_corr ≥ 0,8` y `agreement ≥ 85 %`. Una versión nueva sigue aprobada solo si los cumple y `agreement` cae menos de 3 puntos.
- Sombra: `shadow_rate` 10 %, `shadow_target` 500, mantenimiento 1 %. Usa como mucho el 50 % de lo que quede de RPD o del presupuesto. Nunca reserva si el proveedor está en cuarentena.
- Cola: a los 5 intentos el trabajo pasa a `dead`. Al terminar se borra el `payload`. La purga borra las filas cerradas de más de 7 días. Se guardan las últimas 5.000 muestras por pareja. El 20 % de las muestras se reserva para medir (`holdout`).
- Hay un refit por pareja cuando llegan 50 muestras nuevas, o cada hora si hay alguna.
- Cloudflare admite hasta 64 preguntas y Liquid hasta 128. Unidades por millón de tokens de entrada: clef-flash 3.455 y clef 21.818. El presupuesto de Cloudflare es de 10.000 Neurons al día, con día natural UTC.
- Proveedores de pago: `typesafe`, `perplexity`, `liquid` una vez gastado el crédito, y las rutas de decisión de OpenRouter. Nunca entran solos en la cadena. La sombra y los lotes solo gastan con `paid_calibration_cap_usd > 0` (por defecto 0), sumando `cost_usd` del mes natural UTC.
- Nunca se guarda el `state` de un cliente fuera de `decision_jobs.payload`, y el payload se borra al cerrar el trabajo.
- `usage_events.strategy` vale `"decision"` para el tráfico real y `"decision_shadow"` para la sombra y los lotes.
- Los textos del panel y de las respuestas de error van en español. Los identificadores del código van en inglés.

## Puntos que revisar

Son entradas o fallos que el diseño no cubre y que es fácil que muerdan. Cada uno tiene su test en la tarea indicada.

1. **El proveedor contesta a medias o con otra forma.** Falta un id de pregunta, llega otro tipo o una opción que no está en `criteria`. Se trata como `PARSING`, se pasa al siguiente candidato y nunca se devuelve una respuesta parcial. Test en la Tarea 5 (adaptador) y en la 7 (router).
2. **Controles mal formados.** La cabecera `X-FreeAI-Decision` no es JSON, o el campo `freeai` trae `fallback: "algo"`. Se responde 400 con `detail` en formato TypeSafe, nunca 500, y no se llama a ningún proveedor. Test en la Tarea 7.
3. **Probabilidades fuera de rango.** Un suplente devuelve `1.0000002`, `-0.0` o `NaN`. Lo que está en rango con tolerancia `1e-6` se recorta a [0,1]. `NaN` o un valor que no sea número es `PARSING`. Una suma de `choice` que no sea 1 se reescala. Test en las Tareas 5 y 12.
4. **Una pregunta nueva llega dos veces a la vez.** Dos peticiones simultáneas con la misma huella nueva se registran con un upsert (`ON CONFLICT`): ni 500 ni filas duplicadas, y `request_count` suma 2. Test en la Tarea 9.
5. **El usuario borra la clave o quita un suplente con trabajos en cola.** El trabajo termina como `done`, con `result.skipped="candidate_unavailable"`. No reintenta ni acaba en `dead`. Test en la Tarea 11.

---

## Mapa de archivos

```
backend/app/decisions/__init__.py
backend/app/decisions/schema.py          Tarea 1   pydantic TypeSafe + controles freeai
backend/app/decisions/fingerprint.py     Tarea 6
backend/app/decisions/capabilities.py    Tarea 6
backend/app/decisions/router_core.py     Tareas 7, 9, 14
backend/app/decisions/settings_repo.py   Tarea 9   decision_settings + cadena
backend/app/decisions/questions_repo.py  Tarea 9   decision_questions + samples
backend/app/decisions/jobs.py            Tarea 10
backend/app/decisions/shadow.py          Tarea 11
backend/app/decisions/worker.py          Tarea 11  (+ __main__)
backend/app/decisions/calibration.py     Tarea 12  PAV puro
backend/app/decisions/maps_repo.py       Tarea 13  decision_maps + decision_approvals
backend/app/repositories/budget_repo.py  Tarea 3
backend/app/providers/{cloudflare,liquid,perplexity,typesafe}_provider.py   Tarea 5
backend/app/routers/decisions.py         Tarea 7
backend/app/routers/decisions_admin.py   Tareas 8, 15
backend/alembic/versions/0023_decision_quotas.py      Tarea 3
backend/alembic/versions/0024_decision_queue.py       Tarea 9
backend/alembic/versions/0025_decision_maps.py        Tarea 13
backend/tests/fixtures/typesafe/                      Tarea 1
backend/tests/fixtures/decisions/                     Tarea 5
backend/tests/decision_fakes.py                       Tarea 7
frontend/decisions.js                    Tarea 16
scripts/check_decision_providers.py      Tarea 8
docs/DECISIONS.md                        Tarea 17
```

---

## Fase 1: pasarela (adaptadores, catálogo, `/typesafe/v1/*`, asistente)

### Tarea 1: formato TypeSafe y `schema.py`

**Archivos:**
- Crear: `backend/tests/fixtures/typesafe/openapi-2026-12-14.json`, `backend/tests/fixtures/typesafe/examples/*.json`
- Crear: `backend/app/decisions/__init__.py`, `backend/app/decisions/schema.py`
- Modificar: `backend/requirements-dev.txt` (solo si el SDK es oficial)
- Test: `backend/tests/test_decision_schema.py`

**Interfaces:**
- Produce:
  - `QuestionType = Literal["noul","choice","score"]`. Los demás tipos de TypeSafe se aceptan como `str` y la petición queda marcada como no normalizable.
  - `Question(type: str, instructions: str, criteria: Any)`.
  - `DecisionRequest(model: str | None, state: str | dict | list, questions: dict[str, Question], assets: list | None, freeai: FreeAIControls | None)`, con `extra="allow"` para reenviar los campos que no conocemos.
  - `FreeAIControls(normalize: bool = True, fallback: Literal["approved","none","any"] = "approved", profile: str | None = None)`, con `extra="forbid"`.
  - `Answer`: una unión por `type`. `noul: float`. `choice: str`, `probabilities: dict[str,float]`, `confidence: float`. `score: float`, `probabilities: dict[str,float]`, `confidence: float`, `legend`. Los demás tipos pasan como dict crudo. Los nombres exactos de los campos salen del OpenAPI guardado: si no coinciden con estos, manda el OpenAPI y se ajusta esta lista en el plan.
  - `Usage(input_tokens: int, output_tokens: int = 0)`.
  - `DecisionResponse(model: str, answers: dict[str, Answer], usage: Usage, freeai: dict | None)`.
  - `parse_controls(header: str | None, body_controls: dict | None) -> FreeAIControls`. Lanza `ValueError` con un mensaje en español. El cuerpo manda sobre la cabecera, campo a campo.
  - `def is_normalizable(req: DecisionRequest) -> bool`.

- [ ] **Paso 1: Guarda el contrato.**
  - Descarga `https://api.typesafe.ai/openapi.json` en `backend/tests/fixtures/typesafe/openapi-2026-12-14.json`.
  - Copia de `docs.typesafe.ai` (system-one, errors, list-models, sdk/python responses) un ejemplo de petición y respuesta por tipo (`noul`, `choice`, `score`) y uno de error. Van a `examples/`.
  - Comprueba si el paquete PyPI `typesafe` (0.9.1) es el SDK oficial: su repositorio o su autor tienen que salir enlazados desde docs.typesafe.ai. Si lo es, añade `typesafe==<versión>` a `requirements-dev.txt`. Si no, no lo añadas y anota en el commit que el oráculo es el OpenAPI.

- [ ] **Paso 2: Escribe los tests que fallan.**

```python
def test_examples_roundtrip():          # cada examples/*response*.json → DecisionResponse → mismo dict
def test_request_keeps_unknown_fields():  # {"model":..,"x_extra":1} sigue en model_dump()
def test_controls_body_overrides_header():
    c = parse_controls('{"fallback":"none","profile":"a"}', {"fallback": "any"})
    assert (c.fallback, c.profile, c.normalize) == ("any", "a", True)
def test_controls_bad_json_header_raises(): parse_controls("{no", None)  -> ValueError
def test_controls_unknown_fallback_raises(): parse_controls(None, {"fallback": "algo"}) -> ValueError
def test_controls_unknown_key_raises(): parse_controls(None, {"nrmalize": False}) -> ValueError
def test_is_normalizable():
    # noul+choice+score sin assets → True; con assets → False; con type "box" → False
```

- [ ] **Paso 3:** ejecuta `python -m pytest tests/test_decision_schema.py -v`. Esperado: FAIL (no existe el módulo).
- [ ] **Paso 4:** implementa `schema.py` a partir del OpenAPI.
- [ ] **Paso 5:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 6: Commit.** `git commit -m "feat(decisions): TypeSafe wire schema + saved OpenAPI fixture"`

### Tarea 2: catálogo de decisiones

**Archivos:**
- Modificar: `backend/app/providers/catalog.py`, `backend/app/repositories/user_provider_repo.py` (`_catalog_info`), `scripts/check_catalog.py`
- Test: `backend/tests/test_provider_catalog.py` (se amplía)

**Interfaces:**
- Produce:
  - `DecisionSpec(types: tuple[str,...] = ("noul","choice","score"), max_questions: int | None = None, images: bool = False, units_per_million_input: int | None = None)`. `None` en `max_questions` significa sin límite comprobado.
  - Campos nuevos de `CatalogModel`: `decision: DecisionSpec | None = None`, `canonical: str | None = None` (`None` = el propio `id`) y `paid: bool | None = None` (`None` = hereda del proveedor).
  - Campos nuevos de `CatalogProvider`: `kinds: tuple[str,...] = ("chat",)`, `paid: bool = False`, `daily_budget_units: int | None = None`, `extra_fields: tuple[str,...] = ()` y `paid_note: str = ""`.
  - `def canonical_model(provider: str, model_id: str) -> str`.
  - `def decision_routes(canonical: str) -> list[tuple[str, str]]`: devuelve `(provider, model_id)` en orden del catálogo, los gratuitos primero.
  - `def is_paid(provider: str, model_id: str) -> bool`.
  - `def decision_models(provider: str) -> tuple[CatalogModel, ...]`.
  - `_catalog_info` añade `kinds`, `paid`, `extra_fields`, `daily_budget_units` y `decision_models` (lista de `{id, canonical, paid, price, decision}`).

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
def test_decision_providers_present():
    for n in ("cloudflare","liquid","perplexity","typesafe"): assert CATALOG[n].kinds == ("decision",)
    assert set(CATALOG["openrouter"].kinds) == {"chat","decision"}
def test_cloudflare_budget_and_specs():
    cf = CATALOG["cloudflare"]
    assert cf.daily_budget_units == 10_000 and cf.extra_fields == ("account_id",) and not cf.paid
    flash, full = cf.models
    assert (flash.id, flash.decision.units_per_million_input, flash.decision.max_questions) == ("clef-flash", 3455, 64)
    assert (full.id, full.decision.units_per_million_input) == ("clef", 21818)
def test_liquid_max_questions():  CATALOG["liquid"].models[0].decision.max_questions == 128
def test_canonical_routes():
    assert canonical_model("openrouter", "typesafe/jev-1.14") == "jev-1.14"
    assert decision_routes("jev-1.14") == [("typesafe","jev-1.14"), ("openrouter","typesafe/jev-1.14")]
    assert decision_routes("clef-flash")[0] == ("cloudflare", "clef-flash")
def test_paid_flags():
    assert is_paid("typesafe","jev-1.14") and is_paid("perplexity","pplx-decider-flash-v1.3")
    assert is_paid("openrouter","cloudflare/clef-flash") and not is_paid("cloudflare","clef-flash")
def test_openrouter_decision_models_not_in_chat_chain():
    assert "typesafe/jev-1.14" not in model_chain("openrouter", None)
def test_catalog_version_bumped(): assert CATALOG_VERSION == "2026-12-14"
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_provider_catalog.py -v`. Esperado: FAIL.
- [ ] **Paso 3: Implementa.**
  - Añade las filas de la tabla de §5.8. Los modelos de decisión de OpenRouter llevan `capabilities=("decision",)` y `auto_fallback=False`, para que `model_chain` (chat) los salte; filtra por `"chat" in m.capabilities`.
  - Los precios van en `price=(input, 0.0)`: typesafe 0,042, perplexity 0,02, Cloudflare 0,0 y Liquid a su precio de lista. Compruébalos en la página oficial de precios de cada uno.
  - Liquid lleva `paid=False` y `paid_note="incluye 2 $ de crédito al darse de alta"`.
  - Sube `CATALOG_VERSION` a `"2026-12-14"`.
  - En `check_catalog.py`, los proveedores con `"chat" not in kinds` se listan aparte como «decision provider: check with scripts/check_decision_providers.py» y no cuentan como `unchecked`.
- [ ] **Paso 4:** ejecuta `tests/test_provider_catalog.py` y `tests/test_config_repo.py`. Esperado: PASS (comprueba que `sync_catalog` crea las filas nuevas).
- [ ] **Paso 5: Commit.** `git commit -m "feat(catalog): decision providers, kinds, paid, budget units"`

### Tarea 3: migración 0023 (cuotas por tipo, presupuesto y reserva de sombra)

**Archivos:**
- Crear: `backend/alembic/versions/0023_decision_quotas.py`, `backend/app/repositories/budget_repo.py`
- Modificar: `backend/app/db/models.py`, `backend/app/repositories/rate_repo.py`, `backend/tests/conftest.py`
- Test: `backend/tests/test_rate_repo.py` (se amplía), `backend/tests/test_budget_repo.py`

**Interfaces:**
- La migración hace esto:
  - Añade `rate_events.kind TEXT NOT NULL DEFAULT 'chat'` y `rate_events.shadow BOOLEAN NOT NULL DEFAULT false`.
  - Añade `provider_stats.kind TEXT NOT NULL DEFAULT 'chat'`, con PK `(user_id, provider_name, kind)`.
  - Añade `usage_events.budget_units INTEGER NULL` y `user_providers.extra_encrypted TEXT NULL`.
  - Crea la tabla `provider_budget_usage(user_id, provider_name, day_utc DATE, units BIGINT, shadow_units BIGINT, PK(user_id, provider_name, day_utc))`.
  - Hace `DROP` de `freeai_try_reserve(int,text,int,int)` y crea `freeai_try_reserve(p_user_id INT, p_name TEXT, p_rpm INT, p_rpd INT, p_kind TEXT DEFAULT 'chat') RETURNS BIGINT`, con el mismo cuerpo que en 0014 pero filtrando por `kind`.
  - Crea `freeai_try_reserve_shadow(p_user_id INT, p_name TEXT, p_kind TEXT, p_rpm INT, p_rpd INT, p_max_share NUMERIC, p_daily_cap INT) RETURNS BIGINT`. Devuelve NULL si el proveedor está en cuarentena o sin salud. Si no, concede solo si se cumplen las tres condiciones siguientes, e inserta un `rate_event` con `shadow=true`:
    - `shadow_hoy < p_daily_cap`;
    - si hay RPD, `shadow_hoy < p_max_share * (p_rpd - real_hoy)`, donde «hoy» son las últimas 86.400 s, como `freeai_try_reserve`;
    - RPM libre.
  - Crea `freeai_try_reserve_budget(p_user_id INT, p_name TEXT, p_units BIGINT, p_limit BIGINT, p_shadow BOOLEAN, p_max_share NUMERIC) RETURNS BOOLEAN`, sobre la fila de `(now() AT TIME ZONE 'UTC')::date` con `FOR UPDATE`.
    - Tráfico real: concede si `units + p_units <= p_limit`.
    - Sombra: además exige `shadow_units + p_units <= p_max_share * (p_limit - (units - shadow_units))`.
    - Si concede, suma `p_units` a `units` (y a `shadow_units` si es sombra).
- Produce:
  - `RateRepository.try_reserve(..., kind: str = "chat")` y `try_reserve_shadow(user_id, provider, kind, rpm, rpd, max_share: float, daily_cap: int) -> ReservationToken | None`.
  - `ReservationToken.kind: str = "chat"`.
  - `commit`, `rollback`, `snapshot`, `snapshot_all` y `reset_health` ganan `kind="chat"` y filtran por él.
  - `BudgetRepository(session)`:
    - `try_reserve(user_id, provider, units, limit, *, shadow=False, max_share=1.0) -> bool`;
    - `adjust(user_id, provider, day_utc, delta_units, *, shadow=False) -> None`, que corrige la estimación al real y puede ser negativo, pero nunca deja la cuenta por debajo de 0;
    - `used_today(user_id, provider) -> tuple[int, int]`, que devuelve `(units, shadow_units)`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_kinds_have_separate_counters(seeded_session):
    # rpd=1: una reserva chat y otra decision sobre "openrouter" se conceden las dos; una 2.ª decision → None
async def test_quarantine_is_per_kind(...):  # commit(ok=False, quarantine_seconds=60) en decision; chat sigue reservando
async def test_shadow_leaves_room_for_real(...):
    # rpd=10, real_hoy=6, max_share=0.5 → la sombra concede 2 y la 3.ª devuelve None
async def test_shadow_refused_in_quarantine(...)
async def test_shadow_daily_cap(...):        # daily_cap=1 → 2.ª None
async def test_budget_atomic_and_utc_day(session):
    # limit=100: reserve(60) True, reserve(50) False, adjust(-20), reserve(50) True
    # cambiar el día (fila de ayer con units=100) no afecta a hoy
async def test_budget_shadow_share(...):     # limit=100, real 40 → sombra hasta 30
async def test_old_chat_callers_unchanged(...): # try_reserve sin kind == comportamiento previo
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_rate_repo.py tests/test_budget_repo.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** escribe la migración (`downgrade` deshace todo y recrea la función de 4 argumentos de 0014), los modelos ORM, el repositorio y la lista de TRUNCATE (`provider_budget_usage`).
- [ ] **Paso 4:** ejecuta toda la suite: `python -m pytest -q`. Esperado: todo pasa (el chat no cambia).
- [ ] **Paso 5: Commit.** `git commit -m "feat(db): per-kind quotas, atomic daily budget, shadow reservation (0023)"`

### Tarea 4: credenciales extra e interfaz `decide()`

**Archivos:**
- Modificar: `backend/app/providers/base.py`, `backend/app/repositories/user_provider_repo.py`, `backend/app/repositories/config_repo.py`, `backend/app/orchestrator.py:324-328`, `backend/app/routers/me_providers.py`
- Test: `backend/tests/test_user_provider_extra.py`

**Interfaces:**
- Produce:
  - `BaseProvider.__init__(self, api_key, default_model=None, extra: dict | None = None)` guarda `self.extra = extra or {}`. Los subproveedores que redefinen `__init__` pasan `extra`.
  - `BaseProvider.supports_decisions = False`.
  - `async def decide(self, req: DecisionRequest, model: str, client: httpx.AsyncClient) -> DecisionResult`. La base lanza `NotImplementedError`.
  - `@dataclass DecisionResult(model: str, answers: dict[str, dict], usage_input_tokens: int, usage_output_tokens: int = 0, usage_estimated: bool = False, request_id: str | None = None, raw: dict | None = None)`. `answers` va ya en formato TypeSafe (dict por pregunta).
  - `UserProviderDTO.extra: dict[str,str] | None` y `ProviderConfigDTO.extra: dict | None`, con `to_provider_config()` pasándolo.
  - `UserProviderRepository.upsert(..., extra: dict | None = ...)`. El valor por defecto `...` significa «no tocar». `{}` borra los extras. Se guarda como `encrypt(json.dumps(extra))`.
  - `mask_dto` devuelve `extra` con cada valor pasado por `mask_key`.
  - `UserProviderUpdate.extra: dict[str, str] | None = None`. Un cambio en `extra` también reinicia la salud, igual que un cambio de clave.
  - `_build_provider` pasa `extra=dto.extra`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_extra_roundtrip_encrypted(session, regular_user):
    await repo.upsert(uid, "cloudflare", api_key="t", extra={"account_id": "abc123def456"})
    row = <select user_providers>; assert "abc123" not in row.extra_encrypted
    assert (await repo.get(uid, "cloudflare")).extra == {"account_id": "abc123def456"}
async def test_extra_untouched_when_omitted(...): upsert(api_key="t2") mantiene extra
async def test_patch_masks_extra(client, auth_headers):
    PATCH /api/me/providers/cloudflare {"api_key":"t","extra":{"account_id":"abc123def456"}}
    GET → item["extra"]["account_id"] != "abc123def456"
def test_base_provider_accepts_extra(): GroqProvider(api_key="k", extra={"a":"b"}).extra == {"a":"b"}
```

- [ ] **Paso 2:** ejecuta los tests. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** ejecuta `python -m pytest -q`. Esperado: todo pasa.
- [ ] **Paso 5: Commit.** `git commit -m "feat(providers): encrypted extra credentials + decide() interface"`

### Tarea 5: adaptadores de decisión

**Archivos:**
- Crear: `backend/app/providers/cloudflare_provider.py`, `liquid_provider.py`, `perplexity_provider.py` y `typesafe_provider.py`
- Modificar: `backend/app/providers/openrouter_provider.py`, `backend/app/providers/__init__.py`
- Crear: `backend/tests/fixtures/decisions/<proveedor>_{ok,error}.json`
- Test: `backend/tests/test_decision_providers.py`

**Interfaces:**
- Consume: `DecisionRequest`, `DecisionResult` y `ProviderError`/`ErrorKind`.
- Produce:
  - `DECISION_REGISTRY: dict[str, type[BaseProvider]] = {"cloudflare","liquid","perplexity","typesafe","openrouter"}`.
  - `build_decision_provider(name, api_key, default_model, extra) -> BaseProvider | None`.
  - `validate_answers(req: DecisionRequest, answers: dict) -> dict`, en `app/decisions/schema.py`. Lanza `ProviderError(kind=PARSING)` si falta un id, el tipo no coincide, sobra una opción, hay un `NaN` o un valor que no es número. Recorta lo que está en [−1e-6, 1+1e-6] y reescala las `probabilities` de `choice` y `score` para que sumen 1. Todos los adaptadores lo llaman antes de devolver.
- Rutas de cada adaptador (§5.8):
  - TypeSafe: `POST https://api.typesafe.ai/v1/systemone`, con el cuerpo sin `freeai`.
  - OpenRouter: `POST https://openrouter.ai/api/v1/systemone`, con `model` = el id de la ruta.
  - Liquid: su ruta, con `assets` pasado a `images`.
  - Perplexity: `/v1/decisions`.
  - Cloudflare: `POST https://api.cloudflare.com/client/v4/accounts/{extra['account_id']}/ai/run/@cf/cloudflare/{model}`, con la respuesta sacada de `result`.
- Reglas comunes:
  - `usage.input_tokens` sale del proveedor. Si no lo da, se estima con `estimate_tokens(json.dumps(state)+instrucciones)` y `usage_estimated=True`.
  - Los errores HTTP pasan por `_raise_for_status`. El 529 de TypeSafe es `SERVER_ERROR`.
  - Si Cloudflare no tiene `account_id`, lanza `ProviderError(kind=AUTH, message="falta account_id")` sin llamar a la red.

- [ ] **Paso 1: Guarda los fixtures.** Graba una respuesta correcta y una de error por proveedor, desde la documentación oficial de cada uno o con `scripts/check_decision_providers.py` (Tarea 8) si ya hay clave.
- [ ] **Paso 2: Escribe los tests que fallan.** Usa respx o un `client.post` con AsyncMock, como en `test_embeddings_providers.py`.

```python
@pytest.mark.parametrize("name", ["cloudflare","liquid","perplexity","typesafe","openrouter"])
async def test_ok_fixture_parses(name): result.answers == expected_answers[name]; result.usage_input_tokens > 0
async def test_url_and_body_per_provider(): # comprueba URL exacta; liquid manda "images"; "freeai" no viaja nunca
async def test_cloudflare_missing_account_id_no_network(): ErrorKind.AUTH, mock no llamado
async def test_missing_question_is_parsing():   # respuesta sin "interes" → ErrorKind.PARSING
async def test_unknown_choice_option_is_parsing()
async def test_nan_is_parsing_and_tiny_overflow_clamped(): 1.0000002 → 1.0 ; "NaN" → PARSING
async def test_status_mapping(): 401→AUTH, 429→RATE_LIMITED con retry_after, 529→SERVER_ERROR, 400→CLIENT_ERROR
async def test_usage_estimated_when_absent(): usage_estimated is True
def test_decision_providers_not_in_chat_registry():
    assert "cloudflare" not in PROVIDER_REGISTRY and "openrouter" in DECISION_REGISTRY
```

- [ ] **Paso 3:** ejecuta `python -m pytest tests/test_decision_providers.py -v`. Esperado: FAIL.
- [ ] **Paso 4:** implementa los cinco adaptadores y `validate_answers`.
- [ ] **Paso 5:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 6: Commit.** `git commit -m "feat(providers): decision adapters for Cloudflare, Liquid, Perplexity, TypeSafe, OpenRouter"`

### Tarea 6: huella y capacidades

**Archivos:**
- Crear: `backend/app/decisions/fingerprint.py`, `backend/app/decisions/capabilities.py`
- Test: `backend/tests/test_decision_fingerprint.py`, `backend/tests/test_decision_capabilities.py`

**Interfaces:**
- Produce:
  - `def fingerprint(q: Question) -> str`. Devuelve `"q_" + sha256(canonical_json).hexdigest()`, donde `canonical_json = json.dumps(obj, sort_keys=True, separators=(",",":"), ensure_ascii=False)`.
    - `obj = {type, instructions, criteria}`.
    - En todas las cadenas, los tramos de espacios se reducen a uno y se quitan los de los extremos.
    - En `choice`, la lista de opciones (su ubicación en `criteria` sale del OpenAPI de la Tarea 1) se ordena.
  - `def short(fp: str) -> str`, para el panel: los primeros 6 caracteres del hex, con `…`.
  - `def supports(provider: str, model_id: str, req: DecisionRequest) -> tuple[bool, str | None]`. Devuelve `(False, motivo)` si alguna pregunta tiene un tipo no admitido, si `len(questions) > max_questions` o si hay `assets` y el modelo no admite imágenes. Sin `DecisionSpec`, devuelve `(True, None)`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
def test_same_text_different_id_same_fp()
def test_whitespace_normalized(): "¿Es  interesante?\n" == "¿Es interesante?"
def test_choice_option_order_irrelevant()
def test_choice_option_change_changes_fp()
def test_type_change_changes_fp()
def test_fp_format(): re.fullmatch(r"q_[0-9a-f]{64}", fp)
def test_supports_max_questions(): 65 preguntas → clef-flash (False, "máximo 64 preguntas"); liquid d1.2 True
def test_supports_assets(): con assets y images=False → False
```

- [ ] **Paso 2:** ejecuta los dos archivos de test. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** vuelve a ejecutarlos. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(decisions): question fingerprint + capability matrix"`

### Tarea 7: router y `/typesafe/v1/*` (pasarela sin conversión)

**Archivos:**
- Crear: `backend/app/decisions/router_core.py`, `backend/app/routers/decisions.py`, `backend/tests/decision_fakes.py`
- Modificar: `backend/app/main.py` (incluir el router), `backend/app/metrics.py`
- Test: `backend/tests/test_decisions_endpoint.py`

**Interfaces:**
- Consume:
  - `RateRepository.try_reserve(..., kind="decision")`, `BudgetRepository` y `build_decision_provider`;
  - `catalog.decision_routes`, `canonical_model`, `is_paid` y `capabilities.supports`;
  - `validate_answers`, `UsageEvent` y `PricingRepository.compute_cost_usd`.
- Produce:
  - `ChainEntry(model: str, providers: list[str] | None = None)`. `model` es el id canónico.
    - Con `providers=None`, se usan las rutas no de pago del modelo que el usuario tiene con clave y activas, en el orden del catálogo.
    - Una ruta de pago solo entra si está en `providers`.
    - Si el modelo solo tiene rutas de pago y `providers=None`, valen todas las rutas con clave, porque el usuario eligió ese modelo.
  - `async def default_chain(session, user_id) -> list[ChainEntry]`: el primer modelo de decisión del catálogo para el que el usuario tiene una ruta con clave. En la Tarea 9 lo sustituye `decision_settings.chain` si existe.
  - `def resolve_principal(model_field: str | None, chain: list[ChainEntry]) -> ChainEntry`.
    - `None`, `""`, `"freeai"` y `"freeai-decide"` dan `chain[0]`.
    - `"jev-latest"` da el primer elemento de la cadena cuyo canónico empieza por `jev-`; si no hay, `ChainEntry("jev-1.14")`.
    - Un id de ruta (`typesafe/jev-1.14`) o un canónico da `ChainEntry(canonical_model(...), providers=[proveedor de la ruta])` cuando trae proveedor.
    - Un id desconocido lanza `UnknownModel`, que se traduce a 400.
  - `@dataclass Attempt(provider: str, model: str, error_kind: str | None, detail: str)`.
  - `@dataclass DecisionOutcome(response: DecisionResponse, provider: str, model: str, normalized: bool, fallback_position: int, attempts: list[Attempt])`.
  - `async def decide(session, user_id, req, controls, *, client, strategy="decision") -> DecisionOutcome`. Lanza `AllCandidatesFailed(attempts)` o `ProviderError` (`CLIENT_ERROR`, que corta).
    - En esta tarea los candidatos son solo las rutas del principal. Las rutas a un mismo modelo canónico se sustituyen sin equivalencia (§5.4).
    - Por cada ruta:
      - comprueba `supports` y, si falla, apunta un `Attempt` y pasa a la siguiente;
      - reserva con `try_reserve(kind="decision")` y, si el proveedor tiene `daily_budget_units`, con `BudgetRepository.try_reserve(units = ceil(tokens_estimados * units_per_million_input / 1e6))`;
      - llama a `provider.decide(...)`;
      - si falla, hace commit con `quarantine_seconds_for` y pasa a la siguiente; un `CLIENT_ERROR` corta;
      - si sale bien, hace commit y `adjust` con las unidades reales, y registra el `UsageEvent` con `strategy`, `cost_usd` (de `model_prices`, entrada; 0 en la capa gratuita) y `budget_units`.
    - Bloque `freeai` de la respuesta: `{provider, reference_model, normalized: False, fallback_position, maps: {}, raw_answers: None}`.
  - Rutas en `routers/decisions.py`, con el prefijo `/typesafe` y `require_client`, como en `/v1/*`:
    - `POST /typesafe/v1/systemone`. Pone las cabeceras `X-FreeAI-Provider`, `X-FreeAI-Model` y `X-FreeAI-Normalized: false|true`. El `model` de primer nivel es el modelo de la ruta que contestó, sin el prefijo del proveedor (el formato TypeSafe).
    - `GET /typesafe/v1/models`. Devuelve el formato de `list-models.md` con los modelos de decisión del catálogo para los que el usuario tiene ruta, más `freeai` y `freeai-decide`.
  - Errores, siempre `{"detail": ...}`:
    - 400 si los controles son malos o el modelo es desconocido;
    - 422 si la validación pydantic falla;
    - 401 lo pone `require_client`;
    - 429 con `Retry-After` si el cliente supera su límite;
    - 503 con `detail = {"message": "ningún proveedor de decisión pudo contestar", "attempts": [...]}`;
    - el `CLIENT_ERROR` de un proveedor se devuelve con su estado (`status_for_kind`).
  - Métricas Prometheus en `metrics.py`:
    - `freeai_decision_requests_total{provider,model,outcome}`;
    - `freeai_decision_fallbacks_total{reference_model,candidate_model}`;
    - `freeai_decision_conversions_total`.
  - `tests/decision_fakes.py` define `FakeDecisionProvider` (respuestas o errores programables por modelo, registro de llamadas) y un fixture `fake_decision_registry(monkeypatch)` que lo mete en `DECISION_REGISTRY`.

- [ ] **Paso 1: Escribe los tests que fallan.** Usa el fixture `client` de `test_main_endpoints.py` y una clave de cliente como en `test_security_integration.py`.

```python
async def test_passthrough_ok_has_freeai_block_and_headers():
    r.status_code == 200; r.json()["freeai"]["provider"] == "typesafe"; r.headers["X-FreeAI-Normalized"] == "false"
    r.json()["model"] == "jev-1.14"
async def test_same_model_route_substitutes_without_map():
    # typesafe 429 → openrouter typesafe/jev-1.14 contesta; freeai.fallback_position == 1; normalized False
async def test_client_error_stops_chain():  # 400 en typesafe → openrouter no llamado; 400 devuelto
async def test_all_fail_503_with_attempts(): len(detail["attempts"]) == 2
async def test_partial_answer_tries_next():  # Punto 1: typesafe omite una pregunta → openrouter contesta
async def test_bad_control_header_400_no_provider_called():  # Punto 2
async def test_unknown_fallback_in_body_400():                # Punto 2
async def test_freeai_field_not_forwarded(): "freeai" not in fake.calls[0].body
async def test_jev_latest_alias_maps_to_principal()
async def test_unknown_model_400()
async def test_capability_skip_records_attempt():  # 65 preguntas a clef-flash → siguiente ruta
async def test_usage_event_strategy_and_budget():
    # cloudflare: usage_events.strategy == "decision", budget_units > 0, cost_usd == 0
async def test_budget_exhausted_skips_provider(): # provider_budget_usage lleno → attempt "presupuesto diario agotado"
async def test_models_lists_user_routes()
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decisions_endpoint.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** ejecuta `test_decisions_endpoint.py` y la suite entera. Esperado: PASS.
- [ ] **Paso 5: Test de compatibilidad.** Si en la Tarea 1 se añadió el SDK, crea `tests/test_decision_compat_sdk.py`: el cliente del SDK con `base_url=<asgi>/typesafe`, contra `FakeDecisionProvider`, comprueba que la petición, la respuesta tipada y la excepción de 503 se parsean. Si no hay SDK, valida las respuestas del endpoint contra los esquemas del OpenAPI guardado.
- [ ] **Paso 6: Commit.** `git commit -m "feat(decisions): /typesafe/v1/systemone gateway with quotas, budget and usage"`

### Tarea 8: prueba real, asistente de alta y filtro de la pestaña Proveedores

**Archivos:**
- Crear: `backend/app/routers/decisions_admin.py` (solo la prueba en esta tarea), `scripts/check_decision_providers.py`
- Modificar: `backend/app/main.py`, `frontend/app.js` (`PROVIDER_GUIDES` en ~775, `openSetupWizard` en ~860, `refreshProviders` en ~1446), `frontend/index.html`, `backend/app/main.py:50` (versión), `CHANGELOG.md`
- Test: `backend/tests/test_decisions_admin.py`

**Interfaces:**
- Produce:
  - `POST /api/decisions/providers/{name}/test`, con autenticación del panel (`require_user_id`).
    - Hace una petición `noul` mínima (`state="FreeAI test"`, una pregunta) con el modelo por defecto del proveedor, usando la clave del usuario, por `router_core` con `strategy="decision"`.
    - Si sale bien, devuelve `{ok: true, model, latency_ms, message: "clave válida, modelo <m> responde"}`.
    - Si falla, devuelve `{ok: false, error_kind, message}` con estado 200.
    - Un proveedor sin clave da 404.
  - En el frontend:
    - Entradas de `PROVIDER_GUIDES` para `cloudflare`, `liquid`, `perplexity` y `typesafe`, con `extraFields: [{key, label, help, link}]`. Cloudflare lleva `account_id` y el enlace a la plantilla de token «Workers AI».
    - El asistente pinta los campos extra y manda `extra` en el PATCH. Al guardar un proveedor de decisión, llama a `/test` y muestra el mensaje.
    - `refreshProviders` filtra por `kinds.includes("chat")`.
    - Las tarjetas de pago llevan la marca «de pago · X $/M».
  - `scripts/check_decision_providers.py`: con las claves del entorno (`FREEAI_CHECK_<PROVIDER>_KEY`, más `FREEAI_CHECK_CLOUDFLARE_ACCOUNT_ID`), hace una llamada real por proveedor e imprime el estado, `usage`, las cabeceras de cuota y la latencia. Es manual y no va a CI.
  - Versión `0.13.0` en `main.py:50` e `index.html:35`, entrada en el CHANGELOG y `?v=` subido en los `<script>`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_provider_test_ok(client, auth_headers, fake_decision_registry): r.json()["ok"] is True
async def test_provider_test_auth_error_reported(...): ok False, error_kind "auth"
async def test_provider_test_no_key_404(...)
async def test_catalog_endpoint_exposes_kinds(client, auth_headers):
    items = GET /api/me/providers/catalog; cloudflare["kinds"] == ["decision"]; cloudflare["extra_fields"] == ["account_id"]
```

- [ ] **Paso 2:** ejecuta los tests. Esperado: FAIL.
- [ ] **Paso 3:** implementa el backend y vuelve a ejecutarlos. Esperado: PASS.
- [ ] **Paso 4:** implementa el frontend. Verifícalo con la skill `browser-automation`, con el panel en `docker compose up`:
  - la pestaña Proveedores no muestra Cloudflare;
  - el asistente de Cloudflare pide `Account ID`;
  - no hay errores en la consola.
- [ ] **Paso 5: Commit.** `git commit -m "feat(panel): decision provider wizard with extra fields and live test (v0.13.0)"`

---

## Fase 2: cola, worker, sombra y muestras

### Tarea 9: migración 0024 (ajustes, preguntas, muestras y cola) y registro de preguntas

**Archivos:**
- Crear: `backend/alembic/versions/0024_decision_queue.py`, `backend/app/decisions/settings_repo.py`, `backend/app/decisions/questions_repo.py`
- Modificar: `backend/app/db/models.py`, `backend/app/decisions/router_core.py`, `backend/tests/conftest.py`
- Test: `backend/tests/test_decision_repos.py`

**Interfaces:**
- Tablas (§5.6 y §5.7):
  - `decision_settings`, con PK `user_id` (FK users):
    - `chain JSONB NOT NULL DEFAULT '[]'`;
    - `shadow_rate NUMERIC DEFAULT 0.10`, `shadow_target INT DEFAULT 500`, `shadow_maintenance_rate NUMERIC DEFAULT 0.01`;
    - `shadow_max_share NUMERIC DEFAULT 0.5`, `shadow_daily_cap INT DEFAULT 1000` (decisión del plan: 1.000 trabajos de sombra al día por proveedor);
    - `approve_min_n INT DEFAULT 200`, `approve_min_rank_corr NUMERIC DEFAULT 0.8`, `approve_min_agreement NUMERIC DEFAULT 0.85`, `max_agreement_drop NUMERIC DEFAULT 0.03`;
    - `paid_calibration_cap_usd NUMERIC DEFAULT 0`;
    - `updated_at`.
  - `decision_questions`, con los campos de §5.7, PK `(user_id, fingerprint)` y un índice en `(user_id, last_id, profile)`.
  - `decision_samples`, con los campos de §5.7 y un índice en `(user_id, fingerprint, reference_model, candidate_model, created_at DESC)`.
  - `decision_jobs`:
    - `id BIGSERIAL`, `user_id`, `kind TEXT` (shadow, batch_item, refit), `payload JSONB NULL`, `status TEXT` (queued, running, done, failed, dead);
    - `attempts INT DEFAULT 0`, `run_after TIMESTAMPTZ DEFAULT now()`, `locked_until`, `worker_id`;
    - `dedupe_key TEXT NULL`, `batch_id BIGINT NULL`, `result JSONB NULL`, `last_error TEXT NULL`, `created_at`, `finished_at`;
    - índice en `(status, run_after)`;
    - índice único parcial en `(user_id, dedupe_key)` con `WHERE status IN ('queued','running')`.
  - `decision_batches(id, user_id, created_at, total INT, done INT, failed INT)`.
- Produce:
  - `SettingsRepository(session)`:
    - `get(user_id) -> DecisionSettings` (dataclass con todos los campos y `chain: list[ChainEntry]`; si no hay fila, valores por defecto con `chain=[]`);
    - `put(user_id, **fields) -> DecisionSettings`.
  - `@dataclass Sample(id: int, ref_answer: dict, cand_answer: dict, source: str, holdout: bool, created_at: datetime)`.
  - `QuestionsRepository(session)`:
    - `touch(user_id, fp, q: Question, last_id: str, profile: str | None) -> None`, un upsert `ON CONFLICT DO UPDATE` que pone `last_seen=now()`, `request_count += 1` y `last_id`. Si es una huella nueva y existe otra con el mismo `(last_id, profile)` sin `superseded_by`, pone `superseded_by` de la antigua a la nueva;
    - `add_samples(user_id, fp, ref_model, cand_model, pairs: list[tuple[dict, dict]], source: str, rng=random.random) -> int`, que marca `holdout = rng() < 0.2`;
    - `count_samples(user_id, fp, ref, cand, since: datetime | None = None) -> int`;
    - `samples(user_id, fp, ref, cand, *, holdout: bool | None = None, limit=5000) -> list[Sample]`;
    - `purge_samples(keep_per_pair=5000) -> int`.
  - `router_core.decide` usa `SettingsRepository.get().chain` si no está vacía, y si no `default_chain`. Después de validar, llama a `touch` con cada pregunta normalizable usando `controls.profile`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_settings_defaults(session, regular_user): s.shadow_rate == 0.10 and s.approve_min_n == 200 and s.paid_calibration_cap_usd == 0
async def test_touch_concurrent_same_fp(sessionmaker, regular_user):  # Punto 4
    await asyncio.gather(touch(...), touch(...))  # dos sesiones
    row.request_count == 2; una sola fila
async def test_changed_text_links_superseded()
async def test_holdout_fraction(): rng determinista → 20 % exacto en 100 muestras
async def test_purge_keeps_last_5000_per_pair(): 5003 insertadas → quedan 5000, las más nuevas
async def test_endpoint_registers_questions(client, ...): tras POST, decision_questions tiene la huella con profile del control
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decision_repos.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa la migración, el ORM, los repositorios, la llamada desde `router_core` y la lista de TRUNCATE.
- [ ] **Paso 4:** ejecuta la suite entera. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(db): decision settings, questions, samples and job tables (0024)"`

### Tarea 10: la cola (`jobs.py`)

**Archivos:**
- Crear: `backend/app/decisions/jobs.py`
- Test: `backend/tests/test_decision_jobs.py`

**Interfaces:**
- Produce:
  - Constantes `MAX_ATTEMPTS = 5` y `LEASE_SECONDS = 60`.
  - `def backoff_seconds(attempts: int) -> int`: `min(30 * 2 ** (attempts - 1), 3600)`.
  - `async def enqueue(session, user_id, kind, payload, *, dedupe_key=None, batch_id=None, run_after=None) -> int | None`. Devuelve `None` si ya hay uno vivo con la misma `dedupe_key` (`ON CONFLICT DO NOTHING`).
  - `async def claim(session, worker_id, limit=10) -> list[Job]`.
    - Primero devuelve a `queued` los trabajos `running` con `locked_until < now()`.
    - Después hace el `SELECT … WHERE status='queued' AND run_after<=now() ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT :n` y los pone en `running`, con `attempts+1`, `locked_until=now()+LEASE` y `worker_id`.
  - `async def finish(session, job_id, result: dict | None = None) -> None`: `status=done`, `payload=NULL`, `finished_at=now()`, y suma a `decision_batches.done` si tiene `batch_id`.
  - `async def fail(session, job, error: str) -> None`. Con `attempts >= MAX_ATTEMPTS`, pone `dead` y `payload=NULL` y suma a `decision_batches.failed`. Si no, pone `queued` con `run_after=now()+backoff_seconds(attempts)`.
  - `async def defer(session, job_id, until: datetime, reason: str) -> None`: vuelve a `queued` sin gastar un intento (`attempts-1`).
  - `async def retry(session, job_id) -> bool`: de `dead` a `queued`, con `attempts=0`. El payload ya no existe, así que solo vale para `refit`. Para `shadow` y `batch_item` devuelve `False`; el panel lo explica.
  - `async def purge_closed(session, older_than_days=7) -> int`.
  - `async def stats(session, user_id=None) -> dict`: `{queued, running, dead, oldest_queued_age_s}`.
  - `@dataclass Job(id, user_id, kind, payload, attempts, batch_id)`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_two_workers_never_claim_same(sessionmaker):
    enqueue 20; gather(claim(s1,"a",15), claim(s2,"b",15)) → ids disjuntos, total 20
async def test_expired_lease_requeued(): locked_until en el pasado → otro claim lo recoge
async def test_fifth_failure_is_dead_and_payload_cleared()
async def test_backoff_schedule(): [backoff_seconds(n) for n in 1..8] == [30,60,120,240,480,960,1920,3600]
async def test_finish_clears_payload()
async def test_dedupe_key_single_live_job(): 2.º enqueue → None; tras finish, enqueue vuelve a funcionar
async def test_defer_does_not_consume_attempt()
async def test_purge_closed_7_days()
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decision_jobs.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(decisions): Postgres job queue with leases, backoff and dead-letter"`

### Tarea 11: sombra y worker

**Archivos:**
- Crear: `backend/app/decisions/shadow.py`, `backend/app/decisions/worker.py`, `backend/app/decisions/__main__.py`
- Modificar: `backend/app/decisions/router_core.py`, `backend/app/lifecycle.py` (arranque y purga), `backend/app/settings.py`, `backend/app/metrics.py`
- Test: `backend/tests/test_decision_shadow.py`

**Interfaces:**
- Consume: `jobs.*`, `QuestionsRepository`, `SettingsRepository`, `RateRepository.try_reserve_shadow`, `BudgetRepository.try_reserve(shadow=True, max_share=...)`, `catalog.is_paid` y `router_core`.
- Produce:
  - `async def maybe_enqueue_shadow(session, user_id, req, outcome, settings, *, rng=random.random) -> int | None`. Solo actúa si la petición es normalizable y contestó el principal (`fallback_position == 0` o una ruta del mismo modelo).
    - Para cada suplente de `chain[1:]`, la tasa es `shadow_rate` si alguna huella de la petición tiene `count_samples < shadow_target`, y `shadow_maintenance_rate` si no. El suplente entra si `rng() < tasa`.
    - Si entra alguno, encola `kind="shadow"` con este payload: `{state, questions, reference_model, ref_answers, candidates: [ChainEntry...]}`.
    - `router_core.decide` lo llama al final, dentro de un `try` que registra el error en el log y nunca rompe la respuesta.
  - `async def month_paid_spend(session, user_id) -> float`: suma `cost_usd` de `usage_events` con `strategy='decision_shadow'` del mes natural UTC.
  - `async def run_shadow_job(session, job, *, client) -> dict`. Por cada suplente:
    - si el suplente ya no está en la cadena o no tiene ruta con clave, se salta con el motivo `candidate_unavailable`;
    - si la ruta es de pago y `month_paid_spend >= paid_calibration_cap_usd`, se aplaza con `defer` al día 1 del mes siguiente a las 00:00 UTC, con el motivo `tope de pago`;
    - si no, reserva con `try_reserve_shadow` y el presupuesto de sombra;
    - si no hay cuota, aplaza con `defer` 15 minutos;
    - si hay cuota, llama a `decide()` en ese proveedor, registra el `UsageEvent(strategy="decision_shadow")` y guarda las muestras con `add_samples(source="shadow")`.
    - Devuelve `{"samples": n, "skipped": {...}}`.
  - `async def run_batch_item(session, job, *, client) -> dict`: llama al principal (con reserva de sombra y `strategy="decision_shadow"`) y después hace lo mismo que `run_shadow_job` con `source="batch"`.
  - `async def run_worker(sessionmaker, *, worker_id: str, batch_size=10, poll_seconds=2.0, stop: asyncio.Event) -> None`.
    - Bucle: `claim`, `dispatch` según `kind` (`shadow`, `batch_item`; `refit` se añade en la Tarea 13), y `finish`, `fail` o `defer`.
    - Una excepción en un trabajo termina en `fail(job, str(e))`.
    - Cada hora llama a `schedule_hourly_refits` (Tarea 13; hasta entonces no hace nada).
  - `settings.decision_worker: Literal["inline","off"] = "inline"`, leído de `FREEAI_DECISION_WORKER`. `lifecycle` arranca `run_worker` como tarea si vale `inline` y la cancela en el `finally`, igual que `_periodic_purge`.
  - `_periodic_purge` añade `jobs.purge_closed()` y `QuestionsRepository.purge_samples()`.
  - `python -m app.decisions.worker` (`__main__.py`) crea el engine y el sessionmaker desde `get_settings()` y llama a `run_worker` hasta recibir SIGTERM.
  - Métricas: `freeai_decision_jobs_queued`, `freeai_decision_jobs_dead` y `freeai_decision_oldest_job_age_seconds` (gauges actualizados por el worker con `jobs.stats()`).

- [ ] **Paso 1: Escribe los tests que fallan.** Usa `FakeDecisionProvider` y un `rng` inyectado.

```python
async def test_learning_rate_then_maintenance(): n<500 con rng=0.05 → encola; n>=500 con rng=0.05 → no; rng=0.005 → sí
async def test_no_shadow_when_fallback_answered()
async def test_no_shadow_for_non_normalizable()
async def test_shadow_job_stores_samples_and_clears_payload(): samples==1 por pregunta; job.payload is None; usage strategy "decision_shadow"
async def test_shadow_defers_without_quota(): try_reserve_shadow → None ⇒ job queued, run_after ≈ +15 min, attempts igual
async def test_paid_candidate_needs_cap(): cap 0 → defer a mes siguiente; cap 1.0 y gasto 0 → se ejecuta
async def test_removed_candidate_finishes_done():   # Punto 5
    quitar el suplente de la cadena (o borrar su clave) → job done, result.skipped == {"<model>": "candidate_unavailable"}
async def test_worker_loop_processes_and_stops(sessionmaker): stop.set() tras 1 trabajo → done
async def test_shadow_failure_never_breaks_response(client, ...): enqueue lanza → POST sigue en 200
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decision_shadow.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** ejecuta la suite entera. Esperado: PASS.
- [ ] **Paso 5:** sube la versión a `0.14.0`, añade la entrada al CHANGELOG y el servicio comentado `freeai-worker` en `docker-compose.yml`, con la misma imagen, `command: python -m app.decisions.worker` y `FREEAI_DECISION_WORKER=off` en `freeai` al activarlo.
- [ ] **Paso 6: Commit.** `git commit -m "feat(decisions): shadow sampling and queue worker (inline or standalone) (v0.14.0)"`

---

## Fase 3: ajuste, versiones, aprobaciones y conversión

### Tarea 12: calibración en Python puro

**Archivos:**
- Crear: `backend/app/decisions/calibration.py`
- Test: `backend/tests/test_decision_calibration.py`

**Interfaces:**
- Produce:
  - `def pav(xs: list[float], ys: list[float]) -> list[tuple[float, float]]`. Ajusta una regresión isotónica creciente. Devuelve los puntos de corte `(x, y)` ordenados por `x`: uno por bloque, con `x` igual a la media de las `x` del bloque y `y` igual a la media de sus `y`. Los empates en `x` se agrupan antes.
  - `def apply_curve(knots, x: float) -> float`. Interpola linealmente entre puntos, devuelve el valor del extremo fuera del rango y recorta a [0,1]. Con un solo punto devuelve su `y`.
  - `def fit_question(qtype: str, samples: list[Sample]) -> dict`. Devuelve `knots`: `{"_": [...]}` en `noul`, o `{opción: [...]}` en `choice` y `score`.
  - `def convert_answer(qtype: str, answer: dict, knots: dict, criteria) -> dict`.
    - `noul`: aplica la curva.
    - `choice`: aplica la curva de cada opción y reescala para que sumen 1. Si todas quedan en 0, deja la distribución original. `choice` es el argmax y `confidence` su probabilidad.
    - `score`: hace lo mismo y `score` pasa a ser el valor esperado sobre los niveles; `confidence` es la máxima y `legend` no cambia.
    - Una opción sin curva conserva su probabilidad antes del reescalado.
  - `def spearman(a: list[float], b: list[float]) -> float`, con rangos medios en los empates. Si alguna serie es constante, devuelve 0.0.
  - `def metrics(qtype, fit_samples, holdout_samples, knots, cut_points: list[float] | None) -> dict`. Devuelve `{n, n_holdout, agreement, mae, rank_corr}` sobre el holdout (§5.5).
    - `agreement` en `noul` exige el mismo lado de 0,5 y de cada corte.
    - `rank_corr` es la de Spearman entre la probabilidad cruda del suplente y la del principal (en `choice` y `score`, sobre la probabilidad de la opción ganadora del principal).
    - `n` es el total de muestras.
  - `def meets_gates(m: dict, s: DecisionSettings) -> list[str]`. Devuelve la lista de motivos en español; vacía si cumple. Ejemplo: `"faltan 38 muestras (162/200)"`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
def test_pav_already_monotone(): pav([0,.5,1],[0,.5,1]) == [(0,0),(.5,.5),(1,1)]
def test_pav_pools_violation(): pav([0,1,2],[1,0,2]) == [(0.5,0.5),(2,2)]
def test_pav_constant(): pav([.1,.2,.3],[.4,.4,.4]) → un bloque y=.4
def test_pav_ties_in_x()
def test_apply_interpolates_and_clamps(): apply_curve([(0.2,0.1),(0.8,0.9)], 0.5) == pytest.approx(0.5); x=0 → 0.1; x=1 → 0.9
def test_apply_never_outside_unit(): knots con y=1.2 por datos ruidosos → 1.0
def test_choice_renormalized_and_argmax()
def test_score_expected_value_and_legend_kept()
def test_order_preserved(): p_a > p_b crudos ⇒ convertidos p_a >= p_b
def test_spearman_known(): perfecta 1.0, inversa -1.0, constante 0.0
def test_agreement_uses_cut_points(): ref .45, cand-conv .38 con corte .4 → no coincide
def test_gates_messages(): n=162 → ["faltan 38 muestras (162/200)"]
def test_out_of_range_inputs_clamped():  # Punto 3: x=1.0000002 o -0.0 no rompen
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decision_calibration.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa con el PAV clásico de pila de bloques.
- [ ] **Paso 4:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(decisions): pure-Python isotonic calibration and metrics"`

### Tarea 13: migración 0025 (mapas y aprobaciones), refit y vigencia

**Archivos:**
- Crear: `backend/alembic/versions/0025_decision_maps.py`, `backend/app/decisions/maps_repo.py`
- Modificar: `backend/app/decisions/worker.py`, `backend/app/decisions/questions_repo.py`, `backend/app/db/models.py`, `backend/tests/conftest.py`
- Test: `backend/tests/test_decision_approvals.py`

**Interfaces:**
- Tablas:
  - `decision_maps`, con los campos de §5.7 y un único `(user_id, fingerprint, reference_model, candidate_model, version)`.
  - `decision_approvals`, con los campos de §5.7 y PK `(user_id, fingerprint, reference_model, candidate_model)`.
- Produce:
  - `@dataclass MapVersion(version: int, knots: dict, metrics: dict, n_samples: int, created_at: datetime)`.
  - `@dataclass Approval(state: str, map_version: int, reason: str | None, updated_by: str, updated_at: datetime)`.
  - `MapsRepository(session)`:
    - `latest(user_id, fp, ref, cand) -> MapVersion | None`, `get(…, version) -> MapVersion | None` y `versions(…) -> list[MapVersion]`;
    - `create(user_id, fp, ref, cand, knots, metrics, n_samples) -> MapVersion`, con `version = max + 1`;
    - `approval(user_id, fp, ref, cand) -> Approval | None`;
    - `approve(user_id, fp, ref, cand, version: int | None, by: str, settings) -> Approval`. Lanza `GateNotMet(reasons)` si esa versión no cumple los requisitos;
    - `suspend(…, reason, by)` y `revoke(…, reason, by)`;
    - `active_map(user_id, fp, ref, cand) -> MapVersion | None`: la versión aprobada si `state='approved'`, y si no `None`.
  - `async def run_refit(session, job) -> dict`, con payload `{fp, reference_model, candidate_model}`.
    - Lee las muestras, ajusta con `fit_question` sobre las que no son holdout, mide con `metrics` sobre el holdout y los cortes de la pregunta, y crea la versión.
    - Si hay una aprobación `approved`:
      - si la versión nueva cumple los requisitos y `agreement_prev - agreement_new < max_agreement_drop`, `map_version` pasa a la nueva;
      - si no, `state='suspended'`, con `reason="la versión vN empeora: coincidencia X % → Y %"` o los motivos de `meets_gates`.
  - `async def maybe_schedule_refit(session, user_id, fp, ref, cand) -> None`, que se llama después de `add_samples`. Si hay al menos 50 muestras nuevas desde la última versión, hace `enqueue(kind="refit", dedupe_key=f"refit:{fp}:{ref}:{cand}")`.
  - `async def schedule_hourly_refits(session) -> int`: hace lo mismo para toda pareja con al menos una muestra posterior a su última versión.
  - El worker pasa `refit` a `run_refit`.
  - La invalidación al cambiar de principal es implícita: las aprobaciones y los mapas van ligados a `reference_model`, así que con otro principal no hay ninguno vigente. `PUT /settings` lo exige confirmado (Tarea 15).

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_refit_creates_versions(): 2 refits → versiones 1 y 2
async def test_approve_blocked_by_gates(): GateNotMet con motivos
async def test_approve_ok_then_active_map()
async def test_better_version_auto_advances(): map_version pasa a 2
async def test_worse_version_suspends():        # agreement 0.90 → 0.86 (cae 4 puntos) → suspended, active_map None
async def test_fails_gates_suspends()
async def test_refit_scheduled_after_50_samples_once(): 2 lotes de 50 seguidos → 1 trabajo vivo (dedupe)
async def test_hourly_refit_schedules_pairs_with_new_samples()
async def test_principal_change_has_no_active_maps(): active_map(fp, "clef", cand) None tras aprobar con ref "jev-1.14"
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decision_approvals.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa la migración, el ORM, el repositorio, `run_refit`, la programación de refits y la lista de TRUNCATE.
- [ ] **Paso 4:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(decisions): versioned maps, approvals and auto-suspend on regression (0025)"`

### Tarea 14: conversión en el router

**Archivos:**
- Modificar: `backend/app/decisions/router_core.py`, `backend/app/metrics.py`
- Test: `backend/tests/test_decisions_endpoint.py` (se amplía)

**Interfaces:**
- Consume: `MapsRepository.active_map`, `MapsRepository.latest`, `calibration.convert_answer`, `fingerprint` e `is_normalizable`.
- Cambia `decide()`. Los candidatos son las rutas del principal, seguidas de cada suplente de la cadena y sus rutas:
  - Con `fallback="none"` o una petición no normalizable, solo entran las rutas del principal.
  - Con `fallback="approved"`, un suplente entra solo si `active_map` existe para **todas** las huellas de la petición.
  - Con `fallback="any"`, entran todos. Los que tienen mapa activo para todas las huellas se convierten; los demás se devuelven sin convertir, con `freeai.normalized=false` y `freeai.unapproved=true`.
  - Con `normalize=false`, se devuelve el crudo de un suplente aprobado, con `normalized=false`.
  - Una respuesta se convierte entera con los mapas del mismo suplente. `freeai.maps = {qid: {version, fingerprint}}` y `freeai.raw_answers` lleva las respuestas crudas.
  - La cabecera `X-FreeAI-Normalized: true` va cuando hubo conversión.
  - Las métricas `freeai_decision_fallbacks_total` y `freeai_decision_conversions_total` suben.
  - `fallback_position` cuenta todas las rutas que se probaron antes.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_unapproved_candidate_never_answers(): principal 429, suplente sin aprobar → 503
async def test_approved_for_2_of_3_questions_not_used()
async def test_approved_candidate_converted(): raw .55 con curva → .40; normalized True; maps[qid].version == aprobada; raw_answers .55
async def test_fallback_none_skips_candidates()
async def test_fallback_any_marks_unapproved(): freeai.unapproved True, normalized False
async def test_assets_only_principal(): con assets y principal caído → 503 sin probar suplentes
async def test_changed_question_text_not_converted(): misma qid, texto nuevo → sin mapa → no usa suplente
async def test_suspended_approval_not_used()
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decisions_endpoint.py -v`. Esperado: FAIL en los nuevos.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** ejecuta la suite entera. Esperado: PASS.
- [ ] **Paso 5:** sube la versión a `0.15.0` y añade la entrada al CHANGELOG.
- [ ] **Paso 6: Commit.** `git commit -m "feat(decisions): approved fallbacks with automatic normalization (v0.15.0)"`

---

## Fase 4: API del panel, pestaña Decisiones y lotes

### Tarea 15: API `/api/decisions/*`

**Archivos:**
- Modificar: `backend/app/routers/decisions_admin.py`
- Test: `backend/tests/test_decisions_admin.py` (se amplía)

**Interfaces** (§5.10; todas con `require_user_id` y limitadas al usuario):
- `GET /settings` devuelve los ajustes, más `routes` (el modelo canónico y sus rutas con clave, `paid` y precio) para pintar la cadena.
- `PUT /settings`:
  - valida que cada `chain[].model` tenga al menos una ruta con clave (si no, 400);
  - si cambia el principal y falta `confirm_principal_change: true`, responde 409 con `{"detail": {"message": "...", "approvals_lost": N}}`;
  - responde 400 si `shadow_rate` o `shadow_max_share` están fuera de [0,1].
- `GET /questions` devuelve filas con `fingerprint`, `short`, `last_id`, `profile`, `request_count`, `type`, `superseded_by` y `candidates: [{model, status, n, version, metrics}]`. `status` vale `sin_datos`, `calibrando`, `listo`, `aprobado`, `suspendido` o `revocado`.
- `GET /questions/{fp}` devuelve lo mismo para una pregunta, más `instructions`, `criteria` y `cut_points`.
- `GET /pairs/{fp}/{candidate}` devuelve `{versions: [...], approval, knots, points: [{x, y}]}`, con como mucho 300 muestras al azar del ajuste para la nube de puntos.
- `POST /pairs/{fp}/{candidate}/approve` con cuerpo `{version?: int}`. Si no se cumplen los requisitos, responde 409 con `{reasons}`.
- `POST /pairs/{fp}/{candidate}/suspend` y `/revoke`, con cuerpo `{reason}`.
- `POST /pairs/{fp}/{candidate}/seed-from/{old_fp}` copia la última versión del mapa de la pareja antigua como versión 1 de la nueva, con `n_samples=0` y `metrics={"seeded_from": old_fp}`. Esa versión no cumple los requisitos, así que no se puede aprobar hasta reunir muestras propias en sombra (§5.3). Nunca crea una aprobación. Devuelve `{version: 1}`.
- `PUT /questions/{fp}/cut-points` con cuerpo `{cut_points: [float]}`, cada valor en (0,1).
- `POST /calibration/batches` recibe un cuerpo JSONL (`text/plain` o un archivo). Con más de 1.000 líneas o una línea mala responde 400 con el número de línea. Si no, crea `decision_batches` y un `batch_item` por línea, y devuelve `{id, total}`.
- `GET /calibration/batches/{id}` devuelve `{total, done, failed, queued}`.
- `GET /jobs?status=dead` devuelve `id`, `kind`, `attempts`, `last_error` y `created_at`, nunca el payload.
- `POST /jobs/{id}/retry` responde 409 «el estado ya se borró; vuelve a enviar el lote» si no es un `refit`.

- [ ] **Paso 1: Escribe los tests que fallan.**

```python
async def test_settings_roundtrip_and_validation()
async def test_principal_change_requires_confirmation(): 409 con approvals_lost; con confirm → 200
async def test_questions_status_labels(): calibrando n/200 → "calibrando", aprobado → "aprobado"
async def test_pair_detail_points_capped_300()
async def test_approve_gate_409_reasons()
async def test_seed_from_never_approves(): versión 1 con n_samples 0; approve → 409; approval None
async def test_cut_points_validation()
async def test_batch_upload_limits(): 1001 líneas → 400; línea 3 mala → 400 "línea 3"
async def test_batch_progress()
async def test_dead_jobs_hide_payload_and_retry_rules()
async def test_other_users_data_invisible(): regular_user no ve preguntas de admin_user
```

- [ ] **Paso 2:** ejecuta `python -m pytest tests/test_decisions_admin.py -v`. Esperado: FAIL.
- [ ] **Paso 3:** implementa.
- [ ] **Paso 4:** vuelve a ejecutarlo. Esperado: PASS.
- [ ] **Paso 5: Commit.** `git commit -m "feat(api): decisions admin API (settings, questions, pairs, batches, jobs)"`

### Tarea 16: pestaña Decisiones

**Archivos:**
- Crear: `frontend/decisions.js`
- Modificar: `frontend/index.html` (un botón de cinta `data-tab="decisions"`, su `<section class="panel" data-panel="decisions">` y el `<script src="decisions.js?v=…">` después de `app.js`), `frontend/charts.js` (`renderCalibrationCurve(el, points, knots)`), `frontend/app.js` (exportar `adminApi` y los helpers de tarjeta en `window.FreeAI` si `decisions.js` los necesita), `backend/app/main.py:50`, `CHANGELOG.md`

**Interfaces:**
- Consume: los endpoints de la Tarea 15 y `/api/me/providers/catalog` (filtrado por `kinds.includes("decision")`).
- Produce: `window.FreeAIDecisions.init()`, que se llama al cambiar a la pestaña.
- Secciones, en el orden de §5.9:
  1. «¿Qué es esto?», siempre visible, con este texto literal de §5.9:
     > Jev dice 0,40 y Clef dice 0,55 para la misma oferta. Después de ver 412 casos, FreeAI sabe que el 0,55 de Clef equivale al 0,40 de Jev. Cuando Jev se queda sin cuota, contesta Clef y tú recibes 0,40, con la marca «convertido».

     Va precedido de dos o tres frases que explican qué es un modelo de decisión, por qué cada modelo tiene su escala y por qué solo se usa un suplente aprobado.
  2. Proveedores: tarjetas de decisión con la cuota de hoy y la parte de sombra (de `provider_budget_usage` o `rate_events`; añade esos campos a `GET /settings.routes` si hacen falta). La de OpenRouter dice «usa la clave de OpenRouter que ya tienes».
  3. Cadena: lista ordenable, con el primero marcado «principal» y las rutas de pago con «de pago · X $/M». Si al guardar llega un 409, se muestra la confirmación con `approvals_lost`.
  4. Preguntas: la tabla con el estado por suplente.
  5. Detalle de una pareja: `renderCalibrationCurve` (eje X suplente, eje Y principal, 0–1), las métricas por versión, los botones aprobar, suspender y revocar (aprobar desactivado con los motivos), y el editor de cortes.
  6. Sombra y lotes: los ajustes, la subida JSONL con progreso cada 2 s y la lista de trabajos `dead`.
- La versión pasa a `0.16.0`, con su entrada en el CHANGELOG.

- [ ] **Paso 1:** implementa `renderCalibrationCurve` y `decisions.js` con el estilo del panel actual (las mismas clases que las tarjetas y tablas de Proveedores y Analítica).
- [ ] **Paso 2: Verifica con la skill `browser-automation`.** Antes, levanta `docker compose up` y siembra con `scripts/seed_decision_demo.py`. El guion se crea en este paso y no va a producción: inserta para el usuario de prueba una pregunta, 250 muestras sintéticas y un refit. Comprueba que:
  - la pestaña carga sin errores en la consola;
  - el texto «¿Qué es esto?» se ve;
  - la curva se dibuja;
  - aprobar con requisitos sin cumplir muestra los motivos;
  - cambiar el principal pide confirmación.
- [ ] **Paso 3: Commit.** `git commit -m "feat(panel): Decisiones tab with explainer, chain, calibration curve and batches (v0.16.0)"`

---

## Fase 5: documentación

### Tarea 17: documentación

**Archivos:**
- Crear: `docs/DECISIONS.md`
- Modificar: `docs/API.md`, `docs/ARCHITECTURE.md`, `docs/DATABASE.md`, `docs/OPERATIONS.md`, `CHANGELOG.md`

**Contenido:**
- `DECISIONS.md` sigue la estructura de `docs/EMBEDDINGS.md`:
  - qué es y cómo apuntar el SDK de TypeSafe a `https://<freeai>/typesafe`;
  - los proveedores y cómo conseguir cada clave gratuita;
  - la cadena;
  - la equivalencia, con el ejemplo de §5.9;
  - los requisitos y la vigencia;
  - los controles `X-FreeAI-Decision` y `freeai`;
  - el bloque `freeai` de la respuesta;
  - los proveedores de pago y el tope;
  - la sombra y los lotes;
  - el worker, con `FREEAI_DECISION_WORKER` y el servicio `freeai-worker`.
- `API.md`: `/typesafe/v1/*` y `/api/decisions/*`.
- `ARCHITECTURE.md`: el paquete `decisions/`, el registro separado y la cola.
- `DATABASE.md`: las migraciones 0023–0025 y sus tablas.
- `OPERATIONS.md`: cómo escalar workers, las métricas, los trabajos `dead` y `scripts/check_decision_providers.py`.

- [ ] **Paso 1:** escribe la documentación. Comprueba que cada endpoint de la Tarea 15 y cada variable de entorno aparece al menos una vez: `grep -c "/api/decisions/" docs/API.md` tiene que dar 12 o más.
- [ ] **Paso 2:** ejecuta la suite entera: `python -m pytest -q`. Esperado: todo pasa.
- [ ] **Paso 3: Commit.** `git commit -m "docs: decision models guide and references"`
