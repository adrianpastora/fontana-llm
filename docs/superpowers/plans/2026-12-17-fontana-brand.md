# Fontana brand rename Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Todo lo que una persona lee dice "Fontana" (by Datanodex) en lugar de "FreeAI", sin cambiar ningún identificador que use otro sistema.

**Architecture:** Un comprobador (`scripts/check_brand.py`) que falla si queda "FreeAI" en prosa, ignorando los identificadores. Se aplica por zonas: código y despliegue, panel, documentación. Al final, renombrado del repo de GitHub con confirmación.

**Tech Stack:** Python 3 (script y pytest), vanilla JS/HTML/CSS, Markdown EN/ES.

**Spec:** `docs/superpowers/specs/2026-12-17-fontana-brand-design.md`

## Global Constraints

- Nombre visible: `Fontana`; byline: `by Datanodex`; repositorio: `fontana-llm`.
- No cambian: `freeai`, `freeai-*`, `X-FreeAI-*`, el bloque `freeai`, `FREEAI_*`, `freeai_*` (volúmenes, métricas, funciones SQL, `localStorage`), `name = "freeai"` de `pyproject.toml`, `window.FreeAI`, `FreeAIControls` y cualquier otro nombre de código, el uid y los jobs de Grafana/Prometheus.
- No se tocan: `docs/superpowers/**` ni las entradas antiguas del `CHANGELOG.md`.
- LICENSE: `Copyright (c) 2026 Datanodex and Fontana contributors`.
- El aviso del log pasa a `Fontana bootstrap token`, y el panel lo nombra igual.
- Las parejas `.md` / `.es.md` cambian juntas.

## Review Focus

1. **Identificador cambiado por error** (un `freeai-auto` o `X-FreeAI-Decision` reescrito en código o en un ejemplo de los docs): los clientes existentes fallarían. `check_brand.py --identifiers BASE` compara los recuentos en los Tasks 1 y 3, y la suite completa corre en el Task 1.
2. **Frase que acaba en "FreeAI."**: el comprobador debe detectarla y no confundirla con `FreeAI.algo` (test en el Task 1).
3. **Panel sin errores de JS** tras cambiar textos de `app.js` y `index.html`: comprobación en el navegador en el Task 2.
4. **Aviso del log y texto del panel desalineados** ("Fontana bootstrap token" en los dos): Task 1 y Task 2.
5. **Enlaces de GitHub rotos** tras el renombrado: el Task 4 los actualiza y comprueba que la URL nueva responde.

---

### Task 1: Comprobador de marca, y código, scripts y despliegue

**Files:**
- Create: `scripts/check_brand.py`, `backend/tests/test_check_brand.py`
- Modify: textos visibles en `backend/app/**` (`main.py` título `Fontana Orchestrator` y docstring, `lifecycle.py` avisos, `crypto.py` comentarios que escribe en `.env`, `routers/setup.py`, `routers/decisions.py` descripción del modelo `freeai`, `routers/providers_admin.py`, `routers/chat.py`, `virtual_models.py`, `metrics.py` HELP, `providers/known_models.py`, `providers/openrouter_provider.py` `X-Title: Fontana Orchestrator`, `decisions/*.py` docstrings), `scripts/*.py`, `deploy/**` (título de Grafana `Fontana — Overview`, comentario del Caddyfile), `docker-compose.prod.yml`, `.github/**` (textos, no las URLs, que van en el Task 4), `backend/pyproject.toml` (`authors = [{ name = "Datanodex and Fontana contributors" }]`), docstrings de `backend/tests/**`.

**Interfaces:**
- Produces: `python scripts/check_brand.py [PATH ...]`: sale con 0 si no hay "FreeAI" en prosa en esas rutas (por defecto, todo el repo bajo git); si lo hay, imprime `path:line: text` y sale con 1. También `find_hits(text: str) -> list[int]` (números de línea) para los tests.

- [ ] **Step 1: Test del comprobador**

`backend/tests/test_check_brand.py` carga `scripts/check_brand.py` con `importlib` y comprueba `find_hits`:
- `"FreeAI routes your prompt"` → `[1]`; `"handled by FreeAI."` → `[1]`; `"FreeAI's gateway"` → `[1]`; `"FREE.AI"` → `[1]`.
- `0` aciertos en: `"model: freeai-auto"`, `"X-FreeAI-Decision"`, `"FreeAIControls()"`, `"window.FreeAI = {"`, `"FreeAI.dataUseNotice"`, `"FREEAI_MASTER_KEY"`, `"Fontana (formerly FreeAI)"`, `"Fontana (antes FreeAI)"`.

- [ ] **Step 2: Verlo fallar**

Run: `cd backend && python -m pytest -q tests/test_check_brand.py`
Expected: FAIL (el script no existe).

- [ ] **Step 3: Implementar `scripts/check_brand.py`**

Patrón de prosa: `(?<![.\w-])(FreeAI(?![\w-]|\.\w)|FREE\.AI)`. Exentas: líneas con `formerly FreeAI` o `antes FreeAI`. Exclusiones de ruta: `docs/superpowers/`, `CHANGELOG.md`, `scripts/check_brand.py`, `backend/tests/test_check_brand.py`. Lista de archivos: `git ls-files` (o las rutas pasadas).
Modo `--identifiers REV`: cuenta, con `git grep -o` en `REV` y en el árbol de trabajo, las apariciones de `freeai-[a-z0-9-]+`, `X-FreeAI-[A-Za-z-]+`, `FREEAI_[A-Z_]+`, `freeai_[a-z_]+`, `window\.FreeAI`, `FreeAIControls` y `"freeai"`; imprime las que difieren y sale con 1 si alguna difiere. Test: `identifier_counts(text) -> Counter` cuenta `freeai-auto` y `X-FreeAI-Decision` en una línea de prosa que también dice FreeAI.

- [ ] **Step 4: Test en verde, y el comprobador en rojo sobre el código**

Run: `cd backend && python -m pytest -q tests/test_check_brand.py && cd .. && python scripts/check_brand.py backend scripts deploy .github docker-compose.yml docker-compose.prod.yml`
Expected: tests PASS; el comprobador FALLA y lista las apariciones.

- [ ] **Step 5: Sustituir la prosa por "Fontana"** en esas rutas. `routers/decisions_admin.py` `"state": "FreeAI test"` → `"Fontana test"`, y su test `test_decisions_admin.py:47` igual; `scripts/check_decision_providers.py` `"FreeAI check"` → `"Fontana check"`.

- [ ] **Step 6: Verificar**

Run: `python scripts/check_brand.py backend scripts deploy .github docker-compose.yml docker-compose.prod.yml && python scripts/check_brand.py --identifiers BASE && cd backend && python -m pytest -q`
Expected: el comprobador sale con 0; `--identifiers BASE` dice que el recuento de identificadores es igual en BASE y en el árbol de trabajo; la suite pasa (686 + los nuevos).

- [ ] **Step 7: Commit** `feat(brand): Fontana in server text, scripts and deploy; brand checker`

### Task 2: Panel

**Files:**
- Modify: `frontend/index.html`, `frontend/app.js`, `frontend/decisions.js`, `frontend/charts.js`, `frontend/styles.css` (solo comentarios y textos).

- [ ] **Step 1: Comprobador en rojo**

Run: `python scripts/check_brand.py frontend`
Expected: FALLA con las apariciones de `index.html`, `app.js`, etc.

- [ ] **Step 2: Cambiar los textos**
- `<title>Fontana // Orchestrator Control</title>`; `og:title` y `twitter:title`: `Fontana — Multi-provider AI orchestrator`.
- Logo: `brand-mark__core` → `FONTANA`; en `brand-meta`, nueva primera línea `<span class="brand-meta__line">BY&nbsp;DATANODEX</span>` antes de `ORCHESTRATOR&nbsp;CONTROL`.
- Pie: `Fontana&nbsp;//&nbsp;orchestrator&nbsp;//&nbsp;running&nbsp;at…`.
- `FreeAI bootstrap token` → `Fontana bootstrap token`; el resto de la prosa → `Fontana` (las guías de claves dicen "the Groq card in Fontana", el nombre de clave de ejemplo `"Fontana"`).
- `window.FreeAI` y `FreeAI.*` no cambian.

- [ ] **Step 3: Verificar**

Run: `python scripts/check_brand.py frontend && cd frontend && node --check app.js && node --check decisions.js && node --check charts.js`
Expected: 0 y sin errores de sintaxis.

Abrir el panel en el navegador (Edge, con el mock de la sesión anterior o con el backend): el logo dice FONTANA con BY DATANODEX, el título de la pestaña dice Fontana, y no hay errores en la consola que vengan del cambio. Captura en claro y en oscuro.

- [ ] **Step 4: Commit** `feat(brand): Fontana by Datanodex in the panel`

### Task 3: Documentación, LICENSE y CHANGELOG

**Files:**
- Modify: todos los `.md` / `.es.md` de la raíz y de `docs/` (salvo `docs/superpowers/`), `docs/providers/*.md`, `LICENSE`, `CHANGELOG.md`.

- [ ] **Step 1: Comprobador en rojo**

Run: `python scripts/check_brand.py`
Expected: FALLA solo con archivos de documentación y `LICENSE`.

- [ ] **Step 2: Editar**
- README.md: título `# Fontana`, subtítulo `by Datanodex`, y justo debajo: `Fontana (formerly FreeAI). The API identifiers keep the freeai prefix for compatibility: model aliases (freeai, freeai-auto…), X-FreeAI-* headers, the freeai response block and FREEAI_* environment variables.` README.es.md, lo mismo en español con `Fontana (antes FreeAI)`.
- Resto de docs: la prosa "FreeAI" → "Fontana"; los identificadores, tal cual.
- `LICENSE`: línea 3 como en Global Constraints.
- `CHANGELOG.md` `[Unreleased]` → `### Changed`: `- **Renamed to Fontana (by Datanodex).** Panel, server text and docs say Fontana. Nothing that clients or installs use changes: model aliases (freeai, freeai-*), X-FreeAI-* headers, the freeai response block, FREEAI_* variables, volumes and metrics keep their names.`

- [ ] **Step 3: Verificar**

Run: `python scripts/check_brand.py && python scripts/check_brand.py --identifiers BASE && git diff --stat -- '*.md'`
Expected: 0 y 0; los `.md` cambian por parejas con sus `.es.md`.

- [ ] **Step 4: Commit** `docs(brand): Fontana by Datanodex across docs, LICENSE and changelog`

### Task 4: Renombrar el repositorio de GitHub

- [ ] **Step 1: Pedir confirmación al usuario** de renombrar `adrianpastora/FREEAI` a `adrianpastora/fontana-llm`. Sin un sí explícito, el task se queda aquí y se apunta como pendiente.
- [ ] **Step 2: Renombrar y apuntar el remoto**

Run: `gh repo rename fontana-llm -R adrianpastora/FREEAI --yes && git remote set-url origin https://github.com/adrianpastora/fontana-llm.git && git ls-remote origin HEAD`
Expected: el `ls-remote` devuelve un hash.

- [ ] **Step 3: Actualizar enlaces** `github.com/adrianpastora/FREEAI` → `github.com/adrianpastora/fontana-llm` en todos los archivos menos `docs/superpowers/`. En el CHANGELOG se actualizan también los enlaces de comparación de las versiones antiguas (solo la URL, no el texto de las entradas).

Run: `git grep -n -i "adrianpastora/FREEAI" -- . ':!docs/superpowers'`
Expected: nada.

- [ ] **Step 4: Commit** `chore(brand): point links at the fontana-llm repository`
