# Nemotron 3.5 Decision gratis y aviso de uso de datos — plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Añadir la ruta de decisión gratis `nvidia/nemotron-3.5-decision-8b:free` de OpenRouter y un dato `data_use` en el catálogo que el panel muestra como aviso al configurar proveedores que entrenan con tus datos o registran el uso.

**Architecture:** `catalog.py` gana el dataclass `DataUse` y un helper que resuelve el valor efectivo (el del modelo manda sobre el del proveedor). La elección automática de la cadena de decisiones ignora las rutas con `data_use`. Las vistas de API existentes añaden el campo y el panel lo pinta con un único helper compartido.

**Tech Stack:** Python 3 / FastAPI / pytest (Postgres en Docker para los tests de API), JS vanilla en `frontend/`.

**Spec:** `docs/superpowers/specs/2026-12-16-nemotron-data-use-design.md`

## Global Constraints

- Todo en `main`, sin ramas. Un commit por tarea.
- Textos del panel y notas del catálogo en inglés. El i18n llega más tarde.
- Solo se marca un proveedor con `data_use` cuando su documentación oficial lo dice. Se guarda la URL de la fuente en un comentario junto a la entrada.
- `policy` ∈ {`"trains_by_default"`, `"logged"`}.
- Una ruta con `data_use` efectivo nunca entra en la cadena automática de decisiones.
- Campos de API nuevos y opcionales (`null` cuando no hay dato). Ningún campo existente cambia.
- `CATALOG_VERSION = "2026-12-16"`.
- Documentación: cada cambio en un `.md` va también a su gemelo `.es.md`.
- Ejecutar tests desde `backend/` con `python -m pytest ...` (Docker con Postgres debe estar levantado; si no, los tests de BD se saltan, y eso no cuenta como pasar).

## Review Focus

1. **Usuario con solo clave de OpenRouter y cadena vacía:** sigue sin cadena automática (Nemotron no se elige solo). Test en Task 3.
2. **Nemotron puesto a mano en la cadena:** se llama a OpenRouter por la ruta gratis sin marcar la casilla de pago. Test en Task 3.
3. **Modelo sin `data_use` propio en un proveedor que sí lo tiene:** hereda el del proveedor; un modelo con el suyo lo sobrescribe. Test en Task 2.
4. **Proveedor sin `data_use`:** la API devuelve `"data_use": null` y el panel no pinta aviso ni marca, sin errores de JS. Test en Task 4 y comprobación en Task 5.
5. **Nota con caracteres HTML:** el panel escapa `note` y solo acepta `opt_out_url` con `https://`. Comprobación en Task 5.

---

### Task 1: Comprobar los datos en las fuentes oficiales

**Files:**
- Modify: `docs/superpowers/specs/2026-12-16-nemotron-data-use-design.md` (sección nueva «Datos comprobados» al final)

**Interfaces:**
- Produces: la lista de proveedores y modelos que llevan `data_use`, con `policy`, `note`, `opt_out_url` y URL de la fuente, y los valores de `DecisionSpec` para Nemotron. Las Tasks 2 y 4 usan esta lista tal cual.

- [ ] **Step 1: Nemotron en OpenRouter.** Confirmar en la página del modelo y en la documentación de OpenRouter (System One / decision API) que `nvidia/nemotron-3.5-decision-8b:free` existe, que se llama por `https://openrouter.ai/api/v1/systemone`, y sus tipos de pregunta, máximo de preguntas e imágenes. Confirmar el aviso de registro de NVIDIA en la capa gratis.
- [ ] **Step 2: Si no responde por `/systemone`, parar** y avisar al usuario. No seguir con las demás tareas.
- [ ] **Step 3: Política de datos** de groq, gemini, mistral, cloudflare, liquid, perplexity, typesafe, openrouter, cohere y nvidia en sus términos o páginas de privacidad oficiales. Por cada uno: ¿entrena por defecto o registra el uso en el plan gratis? ¿Dónde se desactiva?
- [ ] **Step 4: Escribir la sección «Datos comprobados»** en la spec: una línea por entrada marcada, con `policy`, `note`, `opt_out_url` y la fuente. Una línea final con los proveedores que no se marcan.
- [ ] **Step 5: Commit**

```bash
git add docs/superpowers/specs/2026-12-16-nemotron-data-use-design.md
git commit -m "docs(spec): verified data-use facts and Nemotron limits"
```

### Task 2: `DataUse` y la ruta de Nemotron en el catálogo

**Files:**
- Modify: `backend/app/providers/catalog.py`
- Test: `backend/tests/test_provider_catalog.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class DataUse: policy: str; note: str; opt_out_url: Optional[str] = None`
  - `CatalogProvider.data_use: Optional[DataUse] = None` y `CatalogModel.data_use: Optional[DataUse] = None`
  - `def data_use_for(provider: str, model_id: Optional[str] = None) -> Optional[DataUse]`: el del modelo si lo tiene, si no el del proveedor; `None` para un proveedor desconocido.
  - `def data_use_json(du: Optional[DataUse]) -> Optional[dict]`: `{"policy", "note", "opt_out_url"}` o `None`.
  - Canónico `"nemotron-3.5-decision-8b"`.

- [ ] **Step 1: Tests que fallan**

```python
def test_nemotron_free_route():
    routes = decision_routes("nemotron-3.5-decision-8b")
    assert routes == [("openrouter", "nvidia/nemotron-3.5-decision-8b:free")]
    assert not is_paid(*routes[0])
    assert canonical_model("openrouter", "nvidia/nemotron-3.5-decision-8b:free") == "nemotron-3.5-decision-8b"
    assert data_use_for(*routes[0]).policy == "logged"

def test_nemotron_not_in_chat_chain():
    assert "nvidia/nemotron-3.5-decision-8b:free" not in model_chain("openrouter", None)

def test_data_use_model_overrides_provider():
    # openrouter: el modelo Nemotron lleva el suyo; otra ruta hereda el del proveedor (None si no tiene)
    assert data_use_for("openrouter", "nvidia/nemotron-3.5-decision-8b:free").policy == "logged"
    assert data_use_for("openrouter", "typesafe/jev-1.14") == CATALOG["openrouter"].data_use
    assert data_use_for("nope") is None

def test_data_use_values_valid():
    for name, p in CATALOG.items():
        for du in [p.data_use, *(m.data_use for m in p.models)]:
            if du:
                assert du.policy in ("trains_by_default", "logged") and du.note
                assert du.opt_out_url is None or du.opt_out_url.startswith("https://")

def test_data_use_json():
    assert data_use_json(None) is None
    assert data_use_json(DataUse("logged", "n")) == {"policy": "logged", "note": "n", "opt_out_url": None}
```

Y una aserción por cada proveedor que la Task 1 marcó (p. ej. `assert CATALOG["mistral"].data_use.policy == "trains_by_default"`). Cambiar `test_catalog_version_bumped` a `"2026-12-16"`.

- [ ] **Step 2: Ejecutar y ver que fallan**

Run: `cd backend && python -m pytest tests/test_provider_catalog.py -v`
Expected: FAIL (`ImportError` de `DataUse` / `data_use_for`).

- [ ] **Step 3: Implementar** en `catalog.py` las interfaces de arriba. Añadir la ruta Nemotron en `openrouter.models`, después de las rutas de decisión existentes: `capabilities=("decision",)`, `auto_fallback=False`, `price=(0.0, 0.0)`, `canonical="nemotron-3.5-decision-8b"`, `DecisionSpec` con los valores de la Task 1 (`None` en lo no confirmado), y `data_use=DataUse("logged", <nota de la Task 1>, None)`. Poner el `data_use` de los proveedores que marcó la Task 1, con la fuente en un comentario. Subir `CATALOG_VERSION`.
- [ ] **Step 4: Ejecutar y ver que pasan, junto con el catálogo**

Run: `cd backend && python -m pytest tests/test_provider_catalog.py -v && python ../scripts/check_catalog.py`
Expected: tests PASS; `check_catalog.py` no informa de que falte la ruta Nemotron en OpenRouter.

- [ ] **Step 5: Commit**

```bash
git add backend/app/providers/catalog.py backend/tests/test_provider_catalog.py
git commit -m "feat(catalog): data_use policy and free Nemotron 3.5 Decision route"
```

### Task 3: La cadena automática ignora las rutas con `data_use`

**Files:**
- Modify: `backend/app/decisions/router_core.py:139-146` (`default_chain`)
- Test: `backend/tests/test_decision_repos.py`

**Interfaces:**
- Consumes: `catalog.data_use_for(provider, model_id)` (Task 2).

- [ ] **Step 1: Tests que fallan.** Usar los fixtures `client`, `uid`, `fake_decision_registry`, `sessionmaker` y `seeded_session` ya importados en el archivo. Crear la clave de OpenRouter con `UserProviderRepository(seeded_session).upsert(uid, "openrouter", api_key="k")` y no usar el fixture `keys`.

```python
async def test_default_chain_skips_data_use_routes(seeded_session, uid):
    # solo clave de OpenRouter: la única ruta gratis es Nemotron, que registra el uso
    ...
    assert await router_core.default_chain(seeded_session, uid) == []

async def test_nemotron_by_hand_uses_free_route(client, fake_decision_registry, sessionmaker, seeded_session, uid):
    # solo clave de OpenRouter; cadena [ChainEntry("nemotron-3.5-decision-8b")], sin providers
    r = await client.post("/typesafe/v1/systemone", json=_body(model="freeai"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "openrouter"
    assert [c.model for c in fake_decision_registry.calls] == ["nvidia/nemotron-3.5-decision-8b:free"]
```

Si `fake_decision_registry.calls` no guarda el modelo, comprobar `reference_model == "nemotron-3.5-decision-8b"` en la respuesta.

- [ ] **Step 2: Ejecutar y ver que el primero falla**

Run: `cd backend && python -m pytest tests/test_decision_repos.py -k "data_use or nemotron" -v`
Expected: `test_default_chain_skips_data_use_routes` FAIL (devuelve la entrada de Nemotron).

- [ ] **Step 3: Implementar.** En `default_chain`, un canónico solo cuenta si tiene una ruta con clave que sea gratis **y** cuyo `catalog.data_use_for(*r)` sea `None`. Actualizar el comentario.
- [ ] **Step 4: Ejecutar los tests de decisiones**

Run: `cd backend && python -m pytest tests/test_decision_repos.py tests/test_decisions_endpoint.py tests/test_decisions_admin.py -v`
Expected: PASS, incluido `test_empty_chain_uses_default_chain` (sigue eligiendo cloudflare).

- [ ] **Step 5: Commit**

```bash
git add backend/app/decisions/router_core.py backend/tests/test_decision_repos.py
git commit -m "feat(decisions): automatic chain never picks routes with a data-use notice"
```

### Task 4: `data_use` en la API

**Files:**
- Modify: `backend/app/repositories/user_provider_repo.py:23-45` (`_catalog_info`)
- Modify: `backend/app/routers/decisions_admin.py:125-134` (`_route_view`)
- Test: `backend/tests/test_decisions_admin.py`

**Interfaces:**
- Consumes: `catalog.data_use_for`, `catalog.data_use_json` (Task 2).
- Produces (las usa la Task 5):
  - en `/api/me/providers/catalog`: `item["data_use"]` (del proveedor) y `item["decision_models"][i]["data_use"]` (efectivo del modelo);
  - en `GET /api/decisions/settings`: `routes[i].routes[j]["data_use"]` (efectivo de la ruta).
  - Valor: `{"policy", "note", "opt_out_url"}` o `null`.

- [ ] **Step 1: Tests que fallan**

```python
async def test_catalog_endpoint_exposes_data_use(client):
    by = {i["name"]: i for i in (await client.get("/api/me/providers/catalog")).json()}
    assert by["groq"]["data_use"] is None  # o el proveedor que la Task 1 dejó sin marcar
    nem = next(m for m in by["openrouter"]["decision_models"] if m["id"].startswith("nvidia/nemotron-3.5"))
    assert nem["data_use"]["policy"] == "logged"
    # más una aserción por cada proveedor marcado en la Task 1, p. ej. mistral

async def test_settings_routes_carry_data_use(client, seeded_session, regular_user):
    s = (await client.get("/api/decisions/settings")).json()
    nem = next(e for e in s["routes"] if e["model"] == "nemotron-3.5-decision-8b")
    assert nem["routes"][0]["data_use"]["policy"] == "logged"
    jev = next(e for e in s["routes"] if e["model"] == "jev-1.14")
    assert all("data_use" in r for r in jev["routes"])
```

Añadir la clave `"data_use": None` también en la rama de proveedor desconocido de `_catalog_info`.

- [ ] **Step 2: Ejecutar y ver que fallan**

Run: `cd backend && python -m pytest tests/test_decisions_admin.py -k data_use -v`
Expected: FAIL con `KeyError: 'data_use'`.

- [ ] **Step 3: Implementar** los campos con `data_use_json(...)`.
- [ ] **Step 4: Ejecutar toda la suite**

Run: `cd backend && python -m pytest -q`
Expected: todo PASS (la última vez fueron 673 passed y 1 xfailed, más los nuevos).

- [ ] **Step 5: Commit**

```bash
git add backend/app/repositories/user_provider_repo.py backend/app/routers/decisions_admin.py backend/tests/test_decisions_admin.py
git commit -m "feat(api): expose data_use on provider catalog and decision routes"
```

### Task 5: Avisos y marcas en el panel

**Files:**
- Modify: `frontend/app.js`. Helpers junto a `paidLabel` y exportados en `window.FreeAI` (línea ~1045). Aviso en `openSetupWizard` (~972) y en `_pwRenderProviderStep` (~1137). Marca en `renderProvider` (~1335), pasando `data_use: c.data_use` en el `map` de `refreshProviders` (~1640).
- Modify: `frontend/decisions.js`. Marca en `renderProviders` (~143) y en las rutas de `renderChain` (~238-244).
- Modify: `frontend/index.html`. `<div class="wizard__data-use" hidden></div>` entre `.wizard__links` y `.wizard__form` en `#wizardModal`.
- Modify: `frontend/styles.css`. `.data-use-notice` y `.tag--data-use`, junto a `.tag--paid` (~3147), con `--amber` / `--danger` del tema.

**Interfaces:**
- Consumes: los campos `data_use` de la Task 4.
- Produces: `dataUseNotice(du) -> string` (HTML, `""` si `du` es null) y `dataUseTag(du) -> string` (`"trains on your data"`, `"logged"` o `""`), en `window.FreeAI`.

Textos fijos del aviso:
- `trains_by_default`: **"This provider trains on your data by default."** + `note` + enlace **"Turn it off"** a `opt_out_url` (si existe).
- `logged`: **"The free tier logs what you send. Do not send personal or confidential data."** + `note`.

Para la cadena de decisiones, la nota va en el `title` de la marca.

- [ ] **Step 1: Implementar los helpers.** `note` siempre pasa por `escapeHtml`. El enlace solo se pinta si `opt_out_url` empieza por `https://`, con `target="_blank" rel="noopener"`.
- [ ] **Step 2: Pintar el aviso** en los dos asistentes y las marcas en las tarjetas y en las rutas de la cadena.
- [ ] **Step 3: Comprobar la sintaxis**

Run: `node --check frontend/app.js && node --check frontend/decisions.js`
Expected: sin salida.

- [ ] **Step 4: Comprobar en el navegador**, igual que en la v0.16.2: servir `frontend/` con `python -m http.server 5599 --bind 127.0.0.1` y simular la API con Playwright `page.route`, respondiendo los campos `data_use` de la Task 4. Verificar:
  - el aviso de `trains_by_default` con enlace en el asistente de Mistral (o del proveedor marcado), en los dos asistentes;
  - la marca en la tarjeta de ese proveedor;
  - la marca «logged» en la ruta de Nemotron en DECISION > CHAIN;
  - un proveedor con `data_use: null` sin aviso;
  - una `note` con `<b>` que se ve como texto;
  - ningún error en la consola.

  Hacer una captura en modo claro y otra en oscuro. Al terminar, parar el servidor.
- [ ] **Step 5: Commit**

```bash
git add frontend/app.js frontend/decisions.js frontend/index.html frontend/styles.css
git commit -m "feat(panel): data-use notice in key wizards and tags on cards and chain"
```

### Task 6: Documentación y CHANGELOG

**Files:**
- Modify: `docs/DECISIONS.md` y `docs/DECISIONS.es.md`: Nemotron en la lista de modelos y rutas, que no se elige automáticamente, y el aviso.
- Modify: `docs/API.md` y `docs/API.es.md`: campo `data_use` en `/api/me/providers/catalog` y en las rutas de `/api/decisions/settings`.
- Modify: `CHANGELOG.md`, en `[Unreleased]`: `### Added` (ruta Nemotron gratis, `data_use` y avisos) y `### Changed` (la cadena automática ignora las rutas con aviso).

- [ ] **Step 1: Editar las parejas `.md` / `.es.md`** con el mismo contenido. Prosa en español en los `.es.md`; los nombres de campos y las etiquetas del panel, tal cual.
- [ ] **Step 2: Comprobar que no se ha olvidado ningún gemelo**

Run: `git diff --stat -- docs`
Expected: los cuatro archivos cambian por parejas.

- [ ] **Step 3: Commit**

```bash
git add docs/DECISIONS.md docs/DECISIONS.es.md docs/API.md docs/API.es.md CHANGELOG.md
git commit -m "docs: Nemotron free decision route and data-use notices"
```
