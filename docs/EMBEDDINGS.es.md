[English](EMBEDDINGS.md) | Español

# Embeddings

> Embeddings de texto compatibles con OpenAI, detrás del mismo flujo de
> respaldo (fallback), límite de peticiones y analítica que impulsa
> `/v1/chat/completions`. Consulta
> [docs/API.es.md § Embeddings](API.es.md#embeddings) para la referencia HTTP completa;
> esta página cubre el modelo conceptual, las ventajas e inconvenientes de cada
> proveedor y la guía operativa.

## Por qué existe

Las chat completions son solo la mitad de una aplicación LLM típica. Los
pipelines RAG, la búsqueda semántica, el clustering, la deduplicación y los
sistemas de recomendación dependen de los **vectores de embeddings**:
representaciones numéricas densas de un texto que se pueden comparar con la
similitud del coseno.

`POST /v1/embeddings` cubre los embeddings con las mismas decisiones de
arquitectura que el chat:

- un único endpoint compatible con OpenAI,
- respaldo (fallback) entre varios proveedores con control de cuota por usuario,
- telemetría en `usage_events` (visible en el panel de analítica bajo
  `strategy = "embedding"`).

## Proveedores compatibles

| Proveedor | Modelo por defecto   | Dim  | Formato OpenAI | Límite de la capa gratuita (2026-05)     | Uso de tokens notificado |
|-----------|----------------------|------|----------------|------------------------------------------|--------------------------|
| Mistral   | `mistral-embed`      | 1024 | ✅              | ~1 RPS, ~1B tokens/mes                   | ✅                        |
| Gemini    | `text-embedding-004` | 768  | ❌ (adaptador propio) | 1500 RPM, 30k RPD                 | ❌ (siempre 0)            |

Prioridad por defecto en el respaldo: **mistral → gemini**. Puedes cambiarla en
cada petición con `preferred_provider`.

### ⚠ Solo son válidos estos nombres de modelo

El campo `model` debe coincidir con un modelo que el proveedor elegido sirva de
verdad. Fontana **no** traduce los nombres de modelo al estilo OpenAI
(`text-embedding-3-small`, `text-embedding-3-large`, `text-embedding-ada-002`)
a los nativos: los pasa tal cual, y el proveedor responde con
`400 invalid model`.

Opciones seguras:

```json
{"input": "hello"}                                         // uses mistral-embed (default)
{"input": "hello", "model": "mistral-embed"}               // explicit mistral
{"input": "hello", "model": "text-embedding-004", "preferred_provider": "gemini"}
```

Esto **no** funcionará aunque tengas configurada en otro sitio una clave de
OpenAI:

```json
{"input": "hello", "model": "text-embedding-3-small"}      // → 400 Bad Request
```

Si tu cliente tiene fijados nombres de modelo de OpenAI, tienes dos opciones:
1. Omitir el campo `model` (lo recomendado para código nuevo), o
2. Traducir los nombres de OpenAI a los nativos en tu cliente antes de llamar a Fontana.

¿Por qué solo estos dos hoy? Son los proveedores ya integrados en el catálogo
que ofrecen embeddings en su capa gratuita. La capa gratuita de Groq es solo
chat + audio; Cohere tiene embeddings, pero su cuota de prueba gratuita (~33
embeddings/día) es demasiado restrictiva para servir de respaldo. Los
embeddings de OpenRouter dependen de créditos gratuitos limitados y no son una
opción por defecto estable. Añadir cualquiera de ellos más adelante consiste en
implementar `BaseProvider.embed()` en el adaptador; consulta **Añadir un nuevo
proveedor de embeddings** más abajo.

## La regla del «mismo modelo»

Los vectores de modelos distintos **no son comparables**, aunque las
dimensiones coincidan. La similitud del coseno entre un vector de
`mistral-embed` y uno de `text-embedding-004` es ruido.

Consecuencias prácticas:

1. **Etiqueta cada vector almacenado con su `model` + `provider`.** La
   respuesta devuelve ambos campos precisamente para que puedas hacerlo.
2. **Las consultas deben generar el embedding con el mismo modelo usado en la
   ingesta.** Si dejas que el enrutador use el respaldo hacia otro proveedor a
   mitad de sesión, la calidad de la búsqueda se hunde en silencio: los números
   parecen normales, los resultados son erróneos.
3. **Cambiar de proveedor implica recalcular los embeddings de todo tu
   corpus.** Tenlo en cuenta en el presupuesto si piensas migrar.

Para un RAG en producción, el patrón más seguro es fijar un único proveedor y
modelo con `preferred_provider` y `model`, tratar `fallback: false` y mostrar
los fallos como errores explícitos:

```python
resp = client.embeddings.create(
    model="mistral-embed",
    input=documents,
    extra_body={"preferred_provider": "mistral", "fallback": False},
)
```

La cadena de respaldo es útil para usos poco exigentes (búsqueda semántica
ad hoc, clustering exploratorio) en los que la calidad importa menos que la
disponibilidad.

## Petición / respuesta

Consulta [docs/API.es.md § Embeddings](API.es.md#embeddings) para ver el esquema exacto y
ejemplos con curl / SDK de OpenAI. Forma resumida:

```json
// request
{
  "input": ["first doc", "second doc"],
  "model": "mistral-embed",
  "preferred_provider": "mistral",
  "fallback": true
}

// response (OpenAI-compatible + Fontana extensions)
{
  "object": "list",
  "data": [
    {"object": "embedding", "index": 0, "embedding": [...]},
    {"object": "embedding", "index": 1, "embedding": [...]}
  ],
  "model": "mistral-embed",
  "provider": "mistral",                   // Fontana extension
  "usage": {"prompt_tokens": 14, "total_tokens": 14},
  "fallback_position": 1                   // Fontana extension
}
```

El SDK de Python de OpenAI ignora los campos desconocidos, así que
`.embeddings.create()` funciona sin cambios. Los campos `provider` y
`fallback_position` están para que los registres, los uses como etiqueta o
configures alertas con ellos.

## Cómo funciona el bucle de respaldo

Es más simple que el del chat porque no hay streaming, ni puntuación con DSL, ni
ordenación del proveedor preferido según la latencia en vivo: los embeddings son
de una sola vez, y con tan pocos proveedores basta un orden de prioridad fijo.

```
input list
    │
    ▼
 candidates = [mistral, gemini] ∩ user's configured providers with embedding support
    │           ^^ reshuffled if preferred_provider is set
    ▼
 for each candidate:
     reserve RPM/RPD quota  ── at capacity? skip ───────┐
         │                                              │
         ▼                                              │
     call provider.embed()                              │
         │                                              │
      ┌──┴──────────────┐                               │
      ▼                 ▼                               │
    success           failure                           │
      │                 │                               │
      │           record error_kind                     │
      │                 │                               │
      │        auth/client? ── yes ── break loop ───────┤
      │                 │                               │
      │                 └─ transient/429 ─ try next ────┤
      ▼                                                 │
  commit success,                                       │
  return response                                       │
                                                        │
                                                  all exhausted:
                                                  HTTP 5xx with attempts[]
```

La reserva del límite de peticiones pasa por `freeai_try_reserve`, la misma
función plpgsql que protege el tráfico del chat, de modo que N workers
concurrentes no pueden superar de forma acumulada el RPM de la capa gratuita de
un proveedor.

## Telemetría

Cada llamada, con éxito o con fallo, escribe una fila en `usage_events` con:

- `provider_name`: qué adaptador gestionó (o intentó gestionar) la llamada
- `model`: lo que devolvió el proveedor (en `success`); cadena vacía en los demás casos
- `strategy`: la cadena literal `"embedding"`
- `outcome`: `"success"` o un tipo de error (`rate_limited`, `server_error`, …)
- `latency_ms`: duración total de la petición
- `prompt_tokens`: lo notificado por el proveedor (siempre 0 en los embeddings de Gemini)
- `completion_tokens`: siempre 0 en los embeddings
- `fallback_position`: qué candidato de la cadena de prioridad la gestionó

El panel de analítica los recoge automáticamente:

- El gráfico **BY STRATEGY** muestra `embedding` junto a `auto`, `fastest`, etc.
- El gráfico **ERRORS BY KIND** agrupa los fallos de embeddings por tipo de error.
- El gráfico **BY MODEL** separa `mistral-embed` de `text-embedding-004`.
- La sección **HISTORICAL** agrega los embeddings por día igual que el chat.

No hace falta ningún widget nuevo en el panel: tratar la estrategia como dato lo
da gratis.

## Añadir un nuevo proveedor de embeddings

Tres pasos:

1. **Implementa `embed()`** en el adaptador del proveedor
   ([backend/app/providers/base.py](../backend/app/providers/base.py) define
   la firma):

   ```python
   async def embed(
       self,
       texts: list[str],
       *,
       model: Optional[str] = None,
       client: httpx.AsyncClient,
   ) -> EmbeddingResult:
       ...
   ```

   Devuelve un `EmbeddingResult` cuyo `vectors[i]` corresponda a `texts[i]`.
   Si la API del proveedor no notifica los tokens del prompt, deja
   `prompt_tokens=0`; no los inventes.

2. **Establece `supports_embeddings = True`** en la clase del proveedor (el
   mismo patrón del archivo que `supports_streaming` / `supports_vision`).

3. **Regístralo en la lista de prioridades** de
   [backend/app/embeddings.py](../backend/app/embeddings.py): añade el nombre
   del proveedor a `EMBEDDING_PROVIDERS`. La posición define la prioridad en el
   respaldo. Opcionalmente, añade la etiqueta `"embeddings"` a la entrada por
   defecto del proveedor en
   [backend/app/repositories/config_repo.py](../backend/app/repositories/config_repo.py)
   para que el DSL pueda filtrar por ella.

No se necesita ninguna migración de esquema. No se necesita ningún cambio en el
frontend. Las pruebas del nuevo adaptador van en
`backend/tests/test_embeddings_providers.py`; ese archivo documenta el patrón
de mocks.

## Límites y trampas conocidas

- **La capa gratuita de Mistral es de 1 RPS.** Agrupa las entradas siempre que
  puedas: `input` acepta una lista de cadenas y el proveedor genera todos los
  embeddings en una sola llamada HTTP, que cuenta como **un** token del límite
  de peticiones sea cual sea el tamaño del lote.
- **Gemini no notifica el uso de tokens en los embeddings.** La analítica
  mostrará `prompt_tokens = 0` para todo el tráfico de embeddings de Gemini. Es
  una limitación del proveedor, no un fallo: no queremos estimar tokens y
  hacerlos pasar por datos fiables.
- **Sin streaming.** Los embeddings son siempre de una sola vez; el cuerpo de la
  petición no acepta un campo `stream`.
- **Los límites de tamaño de entrada varían según el proveedor.** El máximo de
  Mistral es de ~32k tokens por cuerpo de petición; `text-embedding-004` de
  Gemini trunca las entradas de más de 2048 tokens. Para documentos largos,
  divídelos en fragmentos antes de calcular los embeddings.
- **El proveedor preferido es un filtro estricto, no una sugerencia.** Si
  `preferred_provider` no está configurado para el usuario, recibes un 400: la
  petición *no* se redirige a otro sitio en silencio. Es el mismo
  comportamiento que tiene `preferred_provider` en `/v1/chat/completions`.
