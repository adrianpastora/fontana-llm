[English](STRATEGY_DSL.md) | Español

# Strategy DSL

Referencia del lenguaje declarativo que se usa para definir estrategias de
enrutamiento personalizadas. Sustituye a un antiguo comparador de etiquetas
improvisado dentro de `orchestrator._score()`.

## Contexto

En una iteración anterior, una estrategia era `{name, tags: [str], description}`.
El orquestador comparaba las etiquetas de la estrategia con las del proveedor
mediante igualdad literal de cadenas. Si un usuario creaba una estrategia
`creative` con las etiquetas `["creative", "poetic"]`, obtenía una estrategia
que **parecía** personalizada pero no hacía nada: ningún proveedor tenía esas
etiquetas, así que el bucle de puntuación sumaba cero puntos y el ranking se
degradaba a `weight + headroom + latency_bonus`.

La interfaz no avisaba de ello. El editor de texto aceptaba cualquier cadena.
El resultado era una función que, para cualquier etiqueta inventada por el
usuario, no hacía nada en silencio.

## Objetivo

Sustituir la lista de etiquetas por un pequeño DSL declarativo en el que cada
campo tenga un efecto definido sobre la decisión de enrutamiento. Una
estrategia que compila es una estrategia que hace algo. Una estrategia cuyas
condiciones no coinciden con nada se rechaza al guardarla, no se ignora en
silencio.

## Fuera de alcance

- No es un lenguaje Turing-completo. Sin bucles, sin funciones, sin variables.
- Sin lógica booleana anidada (`AND`/`OR`/`NOT`). Las condiciones son un AND
  implícito dentro de `require`. Si necesitas un OR, divide la estrategia en
  dos.
- Sin inspección del prompt. `auto` sigue siendo un caso especial fijo en el
  código que inspecciona el mensaje y elige una de las estrategias basadas en
  datos.
- No sustituye a `weight`/`rpd_limit`/`enabled` de los proveedores. Siguen
  donde están; el DSL los **lee**.

## Esquema

Se guarda en `strategies.definition` como una única columna JSONB. La columna
`tags` se elimina.

```jsonc
{
  "require": [           // hard filter — providers that fail are excluded
    { "field": "tags", "op": "contains", "value": "coding" }
  ],
  "prefer": [            // soft scoring — adds points to candidates that match
    { "field": "tags",            "op": "contains", "value": "fast",   "weight": 5 },
    { "field": "last_latency_ms", "op": "<",        "value": 1000,     "weight": 3 },
    { "field": "rpd_remaining",   "op": ">",        "value": 0.5,      "weight": 2 }
  ]
}
```

Una estrategia con `require` y `prefer` vacíos ordena los proveedores con la
base `weight + headroom + latency_bonus` ya existente, igual que el caso actual
de «ninguna etiqueta coincide», pero de forma **explícita**.

### Campos disponibles

Estos son los únicos nombres de campo que reconoce el DSL. Cualquier otro es un
error de análisis al guardar.

| Campo             | Tipo      | Origen                                               | Notas                                                  |
|-------------------|-----------|------------------------------------------------------|--------------------------------------------------------|
| `tags`            | string[]  | `provider_configs.tags`                              | Úsalo con `op: contains`                               |
| `name`            | string    | `provider_configs.name`                              | Úsalo con `op: ==` / `!=`                              |
| `weight`          | float     | `provider_configs.weight`                            | Prioridad ajustada a mano por el administrador         |
| `enabled`         | bool      | `provider_configs.enabled`                           | Aquí siempre es true: los proveedores deshabilitados se filtran antes |
| `last_latency_ms` | int       | `ProviderSnapshot.last_latency_ms`                   | La última llamada observada                            |
| `latency_ema_ms`  | float     | `ProviderSnapshot.latency_ema_ms`                    | **Nuevo.** Media móvil exponencial (alpha=0.3). Más estable que `last_latency_ms`: prefiérelo para reglas basadas en latencia |
| `requests_today`  | int       | `ProviderSnapshot.requests_today`                    |                                                        |
| `requests_this_minute` | int  | `ProviderSnapshot.requests_this_minute`              |                                                        |
| `rpd_remaining`   | float     | derivado: `1 - requests_today / rpd_limit` (0..1)    | Campo de conveniencia, normalizado                     |
| `rpm_remaining`   | float     | derivado: `1 - requests_this_minute / rpm_limit`     | Campo de conveniencia, normalizado                     |
| `total_failures`  | int       | `ProviderSnapshot.total_failures`                    |                                                        |

### Operadores

| Op           | Permitido en           | Significado                          |
|--------------|------------------------|--------------------------------------|
| `contains`   | solo string[]          | el array contiene el valor           |
| `==`, `!=`   | escalar (string/number)| igualdad                             |
| `<`, `<=`    | numérico               | menor que                            |
| `>`, `>=`    | numérico               | mayor que                            |
| `in`         | string                 | el valor está en una lista dada      |

Eso es todo. Sin expresiones regulares, sin glob, sin aritmética. Cualquier
otra cosa es un error de análisis.

### Fórmula de puntuación

```
score(provider, strategy):
    if any require fails:
        return -infinity   # excluded
    s = baseline_score(provider)
    for clause in prefer:
        if clause matches:
            s += clause.weight
    s -= 0.5 * in_flight_requests    # concurrency penalty
    return s

baseline_score(provider):
    s  = weight                       # admin priority (0.0–2.0)
    s += rpd_remaining * 1.5          # request headroom (0..1.5)
    s += tpd_remaining * 2.0          # token headroom (0..2.0, highest weight)
    # latency bonus uses EMA when available, falls back to single sample
    latency = latency_ema_ms or last_latency_ms
    if latency < 500ms:    s += 2.0
    elif latency < 1000ms: s += 1.2
    elif latency < 2000ms: s += 0.4
    else:                  s -= 1.0
    # reliability penalty
    s -= 0.1 * min(total_failures, 20)   # cap at -2.0
    return s
```

La base da un peso aproximadamente igual a capacidad, latencia y fiabilidad.
Las peticiones en curso se penalizan para repartir la carga entre proveedores
cuando el tráfico llega en ráfagas. El margen de tokens es el factor con más
peso porque agotar los tokens provoca una cuarentena estricta.

### Reglas de validación (se aplican al guardar)

Una estrategia se rechaza con un error estructurado si:

1. **Campo desconocido** en `require` o `prefer`. El error nombra el campo y
   lista los campos permitidos.
2. **Operador desconocido**, o un operador que no corresponde al tipo del
   campo (p. ej. `last_latency_ms contains 800`).
3. **`weight` ausente o no numérico** en cualquier cláusula de `prefer`.
4. **`require` no coincide con ningún proveedor** al guardar. Error grave: una
   estrategia que no se puede enrutar es un fallo, no una configuración. El
   error indica *qué* cláusula de `require` vacía el conjunto de candidatos.
5. **`prefer` hace referencia a una etiqueta que ningún proveedor tiene**:
   aviso leve, no un error. La estrategia se guarda, pero la respuesta incluye
   un campo `warnings: [...]` para que la interfaz pueda mostrar «esta
   cláusula no se activa hoy, pero lo hará si más adelante añades un proveedor
   con esa etiqueta».

### Ejemplo: reescritura de las estrategias integradas actuales

```yaml
# fastest
require: []
prefer:
  - { field: tags, op: contains, value: fast, weight: 5 }
  - { field: last_latency_ms, op: "<", value: 1000, weight: 3 }

# coding
require:
  - { field: tags, op: contains, value: coding }
prefer:
  - { field: tags, op: contains, value: reasoning, weight: 5 }
  - { field: last_latency_ms, op: "<", value: 2000, weight: 2 }

# vision
require:
  - { field: tags, op: contains, value: vision }
prefer: []

# best_quality
require: []
prefer:
  - { field: tags, op: contains, value: quality, weight: 5 }
  - { field: tags, op: contains, value: reasoning, weight: 4 }

# cheapest
require: []
prefer:
  - { field: tags, op: contains, value: cheap, weight: 5 }
  - { field: rpd_remaining, op: ">", value: 0.5, weight: 3 }

# long_context
require:
  - { field: tags, op: contains, value: long_context }
prefer: []

# reasoning
require: []
prefer:
  - { field: tags, op: contains, value: reasoning, weight: 5 }
  - { field: tags, op: contains, value: quality, weight: 3 }

# auto — special case, NOT in the DSL.
# auto.definition is null. The orchestrator detects auto by name and runs
# detect_auto_strategy(messages) to pick one of the above by signal.
```

## Plan de migración

### Cambio de esquema

Migración de Alembic `0008_strategy_dsl.py`:

1. Añadir la columna `strategies.definition jsonb null`.
2. Para cada fila existente con `is_builtin=true`, asignar a `definition` el
   JSON precalculado de arriba. (`auto` recibe `null` y queda fuera del
   evaluador.)
3. Para cada fila creada por un usuario, escribir `definition = {require: [], prefer: [{field: "tags", op: "contains", value: t, weight: 5} for t in tags]}`.
   Es una reinterpretación sin pérdidas de los datos antiguos.
4. Eliminar la columna `strategies.tags` en la **misma migración**: sin
   universos paralelos.
5. El downgrade es de mejor esfuerzo: vuelve a crear la columna `tags` a
   partir de las cláusulas de `prefer` que tengan la forma antigua y deja
   `definition` atrás. Queda documentado como de un solo sentido para las
   estrategias nuevas que usen campos distintos de las etiquetas.

### Cambios en el código

| Capa         | Qué cambia                                                              |
|--------------|-------------------------------------------------------------------------|
| `db/models`  | `StrategyRow.tags` → `StrategyRow.definition` (jsonb)                   |
| `repositories/strategy_repo` | El DTO cambia `tags: list[str]` por `definition: dict`. `BUILTIN_STRATEGIES` se reescribe con la nueva forma. |
| `app/strategy_dsl.py` (nuevo)  | Analizador + validador + evaluador. ~150 LOC. Funciones puras, sin BD. Con pruebas unitarias completas sin Postgres. |
| `app/orchestrator._score`    | Sustituir el bucle de etiquetas por `dsl.score(provider, snapshot, definition)`. `_resolve_strategy` devuelve `definition` en lugar de `tags`. |
| `app/main.py`                | `POST/PATCH /api/strategies` acepta `definition` en lugar de `tags`. Los errores de validación devuelven 422 con el error estructurado del analizador. |
| `auto_strategy.py`           | Sin cambios. Sigue eligiendo el *nombre* de una estrategia inspeccionando el prompt. |
| `frontend/`                  | El editor de estrategias pasa a ser un constructor de formularios. La tarjeta de estrategia de `app.js` muestra las reglas en lugar de chips de etiquetas. |

### Plan de pruebas

Pruebas nuevas, todas puras (sin BD):

- `test_strategy_dsl_parser.py`: cada regla de validación de arriba, una prueba por regla. ~20 pruebas.
- `test_strategy_dsl_evaluator.py`: fórmula de puntuación, `require` excluye, `prefer` suma, casos límite (todo a cero, campo ausente en el snapshot). ~15 pruebas.

Pruebas existentes que hay que actualizar:

- `test_strategy_repo.py`: sustituir `tags=["fast"]` por `definition={...}` en los fixtures.
- `test_orchestrator.py::test_custom_strategy_is_accepted_and_used`: el mismo cambio de fixture.
- `test_main_endpoints.py`: aserciones del CRUD de estrategias.

Impacto aproximado: se tocan 6 archivos de pruebas existentes, se añaden 2
nuevos, con una variación total de ~250 LOC de código de pruebas.

## Frontend: constructor de formularios

El modal del editor de estrategias pasa a ser un formulario estructurado, no
un textarea.

```
┌─ NEW STRATEGY ─────────────────────────────────────┐
│  NAME       [my_coding              ]              │
│  DESCRIPTION[Tuned for code in EU peak hours]     │
│                                                    │
│  REQUIRE  (provider must satisfy ALL)             │
│  ┌────────────────────────────────────────────┐   │
│  │ FIELD [tags ▾]  OP [contains ▾]  VALUE [coding ▾] │
│  │ FIELD [last_latency_ms ▾] OP [< ▾] VALUE [2000]   │
│  │                                       [+ add] │   │
│  └────────────────────────────────────────────┘   │
│                                                    │
│  PREFER  (each match adds points)                 │
│  ┌────────────────────────────────────────────┐   │
│  │ FIELD [tags ▾] OP [contains ▾] VALUE [fast ▾] WEIGHT [5] │
│  │                                       [+ add] │   │
│  └────────────────────────────────────────────┘   │
│                                                    │
│  ┌─ live preview: 3 providers match ──────────┐   │
│  │ groq      score 8.5  ▓▓▓▓▓▓▓▓▓             │   │
│  │ mistral   score 7.0  ▓▓▓▓▓▓▓               │   │
│  │ cohere    score 4.5  ▓▓▓▓                  │   │
│  └────────────────────────────────────────────┘   │
│                                                    │
│            [CANCEL]      [SAVE STRATEGY]           │
└────────────────────────────────────────────────────┘
```

Puntos clave del diseño:

- **Los desplegables de valores se rellenan con `GET /api/tags`** para
  `field=tags`, con `GET /api/providers` para `field=name`, y son un campo
  numérico normal para los campos numéricos.
- **La vista previa en vivo** es la gran baza. Llama a un endpoint nuevo,
  `POST /api/strategies/preview`, con la definición en edición; el backend
  devuelve la lista de candidatos tal como se ordenaría hoy, sin guardar. El
  usuario ve el efecto de su estrategia *antes* de pulsar guardar.
- **Guardar queda bloqueado** si la validación falla, con el error a nivel de
  campo en línea junto a la cláusula incorrecta.

## Cambios en la API

| Endpoint                    | Antes                                            | Después                                                                      |
|----------------------------|--------------------------------------------------|------------------------------------------------------------------------------|
| `GET /api/strategies`      | `[{name, tags, description, is_builtin}]`        | `[{name, definition, description, is_builtin}]`                              |
| `POST /api/strategies`     | body: `{name, tags, description}`                | body: `{name, definition, description}`; 422 con error estructurado si no es válido |
| `PATCH /api/strategies/:n` | body: `{tags?, description?}`                    | body: `{definition?, description?}`                                          |
| `DELETE /api/strategies/:n` | sin cambios                                      | sin cambios                                                                  |
| `POST /api/strategies/preview` | nuevo                                        | body: `{definition}`, devuelve la lista de proveedores ordenada con sus puntuaciones |
| `GET /api/tags`            | nuevo                                            | devuelve `[{tag, providers: [name]}]`: descubrimiento del vocabulario para el editor |

Cambio incompatible: `tags` desaparece de la API de estrategias. No hay capa
de compatibilidad con versiones anteriores. La migración 0008 reescribe todo
en la BD de una vez; los clientes que sigan enviando `tags` reciben un 422.

## Decisiones de diseño (resueltas)

1. **`last_latency_ms`**: se llamó inicialmente `latency_p50_ms` en el documento de diseño y en los tres primeros commits, pero la implementación solo lee `ProviderSnapshot.last_latency_ms` (la última llamada observada), no un percentil con ventana. El nombre engañoso se cambió en la migración 0009 (2026-04-12). Un p50 real sobre `usage_events` requeriría agregación en el lado de analítica y queda deliberadamente fuera de alcance hasta que llegue el seguimiento de costes; en ese momento la misma infraestructura de agregación producirá ambos. Las estrategias nuevas deben usar `last_latency_ms`; las antiguas guardadas como JSONB las reescribe 0009 en el sitio.

2. **Coste de la vista previa en vivo**: con debounce de 300 ms en el frontend, y el endpoint es solo para administradores. No se expone en la parte pública.

3. **Estrategias creadas por usuarios durante la migración**: la migración 0008 reescribe cada lista de etiquetas existente como un `prefer.contains` por etiqueta con peso 5, sin pérdidas. Los editores que las abran después de la migración verán las cláusulas convertidas automáticamente.

4. **`require` vacío + `prefer` vacío = base**: permitido. La estrategia ordena los proveedores solo con la base. Útil para quien quiera un alias con nombre del comportamiento por defecto.

5. **Filtros basados en `name`**: permitidos. Trampa documentada en este documento: las estrategias por proveedor se rompen cuando se renombran los proveedores.

## Lo que esto NO resuelve

- **Sin despacho condicional.** Una estrategia que diga «usa Gemini para visión y Groq para código» necesita `auto` o dos estrategias separadas, no una sola. El DSL es filtrado por estrategia a propósito, no lógica de enrutamiento.
- **Sin filtros que dependan del prompt.** No puedes escribir `require: prompt_length > 4000`. El DSL solo ve el estado del proveedor, no la petición. La inspección del prompt se queda dentro de `auto_strategy.py`.
- **Sin gestión de vocabulario para las etiquetas.** Las etiquetas siguen siendo cadenas en `provider_configs.tags`. El DSL las lee, pero no las valida al editar un proveedor. (Seguimiento sencillo: imponer un vocabulario en el panel de proveedores, pero separado de este trabajo.)

## Estimación de esfuerzo

| Fase                                             | Variación de LOC (aprox.) |
|--------------------------------------------------|---------------------------|
| `strategy_dsl.py` analizador+validador+evaluador | +250                      |
| Alembic 0008 + actualizaciones de repo/DTO       | +120                      |
| Integración con el orquestador                   | -30 / +20                 |
| Reescritura de las estrategias integradas        | +60                       |
| `GET /api/tags`, `POST /api/strategies/preview`  | +60                       |
| Fixtures de pruebas actualizados + pruebas nuevas| +250                      |
| Constructor de formularios del frontend + vista previa en vivo | +400        |
| Total                                            | ~1100 LOC de variación    |

Se entregó en 4 commits fusionables, con la suite en verde en cada paso:

1. ✅ **Módulo DSL + pruebas + documento de diseño.** `4228c71`:
   `strategy_dsl.py` con 52 pruebas unitarias; aún sin conectar a nada.
2. ✅ **Migración 0008 + cambio de repo/DTO + integración con el orquestador.**
   `99fc2aa`: el backend usa el DSL; durante este commit la API acepta tanto
   `definition` como la forma antigua con `tags`, para que el frontend pueda
   llegar en el commit 3 sin una fusión que rompa nada.
3. ✅ **Constructor de formularios del frontend + `/api/tags` + `/api/strategies/preview`.**
   `fe9d003`: el editor de estrategias pasa a ser un formulario estructurado
   con vista previa en vivo. Las tarjetas de estrategia muestran las reglas
   con los prefijos REQ/PREF.
4. ✅ **Eliminar la capa de compatibilidad con `tags`.** Limpieza final, una
   única forma en la comunicación. `StrategyUpsertIn`/`StrategyOut` exponen
   ahora solo `definition`; `_resolve_definition` y `_derive_legacy_tags` ya
   no existen.

Número de pruebas al terminar la reescritura del DSL: 159 pasando (frente a 99
antes de la reescritura). Desde entonces la suite ha crecido hasta 272.
