[English](API.md) | Español

# Referencia de la API

> La documentación interactiva siempre está disponible en `http://localhost:8000/docs`
> (Swagger UI, generada por FastAPI). Este documento es la versión con criterio
> propio: explica no solo las estructuras, sino también *por qué* los endpoints son como
> son y *cuáles* necesitas de verdad.

## Resumen de autenticación

Hay dos capas de autenticación independientes. La que se aplica depende del prefijo de la ruta.

| Prefijo | Credencial | Cabecera | Cómo se comprueba |
|---|---|---|---|
| `/v1/*` | **Clave de API de cliente** (`fai_…`) emitida desde `POST /api/clients` | `Authorization: Bearer fai_…` | Búsqueda por hash SHA-256 en la tabla `clients` |
| `/api/*` | **Token de administrador** impreso al arrancar (o `FREEAI_ADMIN_TOKEN`) | `X-Admin-Token: adm_…` o `Authorization: Bearer adm_…` | `secrets.compare_digest` contra el token estático del servidor |
| `/api/health`, `/metrics`, frontend estático | — | — | públicas |

### Modo bootstrap

Si la tabla `clients` está vacía **y** `FREEAI_REQUIRE_AUTH=false` (el
valor por defecto), `/v1/*` está abierto, lo que resulta útil para experimentar en el primer arranque. La aplicación
registra una advertencia `bootstrap_mode` al arrancar.

En cuanto creas tu primer cliente, o defines `FREEAI_REQUIRE_AUTH=true`,
`/v1/*` exige una clave Bearer para siempre.

### Token de bootstrap (primer administrador)

En el primer arranque, si todavía no existe ningún administrador ni ningún usuario, Fontana genera un
**token de bootstrap** de un solo uso y lo imprime por la salida estándar:

```
============================================================
  Fontana bootstrap token (one-time, do not share):
    a1b2c3d4e5f6…
  Send it in the X-Bootstrap-Token header when calling
  POST /api/setup/initial or POST /api/auth/register.
  Stored at data/.bootstrap_token until consumed.
============================================================
```

Debe enviarse como `X-Bootstrap-Token: <token>` en la primerísima llamada a
`POST /api/setup/initial` o en el primer `POST /api/auth/register` (que
se convierte en el administrador inicial). Así se evita que alguien se haga con el control de pasada de
instancias recién desplegadas y expuestas a internet antes de que quien las opera
haya podido completar la configuración. El archivo del token se borra en el mismo momento en que se usa.

## Formato de los errores

Todos los errores siguen una de estas dos estructuras:

```json
{"detail": "plain string"}
```

para los errores de validación y los 4xx simples, o:

```json
{
  "detail": {
    "provider": "groq",
    "kind": "rate_limited",
    "message": "Rate limit exceeded"
  }
}
```

para los errores a nivel de proveedor, donde `kind` es el valor del enum
[`ErrorKind`](../backend/app/providers/base.py). El código cliente debe
ramificar según `kind`, no según el texto del mensaje.

Correspondencia con los códigos de estado HTTP (de `main.py::_KIND_TO_STATUS`):

| `kind` | Estado HTTP |
|---|---|
| `client_error` | 400 |
| `auth`, `server_error`, `parsing`, `empty_response`, `content_filtered`, `model_unavailable`, `unknown` | 502 |
| `rate_limited`, `quota_exhausted` | 503 |
| `network`, `deadline` | 504 |

Dos tipos activan el respaldo (fallback) interno, pero casi nunca llegan al cliente
con su propio estado HTTP (un respaldo exitoso los enmascara):

- `empty_response`: el proveedor devolvió HTTP 200, pero con un `content` vacío o
  formado solo por espacios (y sin `tool_calls`). Se trata como transitorio,
  pasa al siguiente proveedor y cuenta como un fallo de salud para el proveedor de origen.
- `content_filtered`: el proveedor bloqueó la salida
  (`finish_reason="content_filter"` o `SAFETY`/`RECITATION`/
  `BLOCKLIST`/`PROHIBITED_CONTENT`/`SPII` de Gemini). Activa el respaldo, pero
  **no** cuenta como un fallo de salud: el proveedor funciona bien, simplemente
  rechazó este prompt concreto.

Cada respuesta incluye `X-Request-ID: <hex>`; inclúyelo al informar de errores.

## Chat completions

### `POST /v1/chat/completions`

**Autenticación:** cliente (o bootstrap)

Compatible con OpenAI. Acepta la carga estándar de chat más los extras de Fontana.

```json
{
  "messages": [
    {"role": "system", "content": "You are terse."},
    {"role": "user", "content": "Why is the sky blue?"}
  ],
  "model": null,
  "strategy": "auto",
  "temperature": 0.7,
  "max_tokens": 512,
  "stream": false,
  "preferred_provider": null,
  "fallback": true
}
```

| Campo | Tipo | Notas |
|---|---|---|
| `messages` | `[{role, content, name?, tool_calls?, tool_call_id?}]` | Obligatorio. `role ∈ {system, user, assistant, tool}`. `content` es `string \| list[block] \| null`: `null` es válido para los turnos de assistant que solo emitieron `tool_calls` y para los turnos `tool` cuyo contenido procede de la ejecución de una herramienta externa. Se aceptan los campos extra compatibles con OpenAI de cada mensaje y se reenvían a los proveedores que hablan el formato de OpenAI. Consulta [Peticiones de visión](#peticiones-de-visión) y [Llamadas a herramientas](#llamadas-a-herramientas) más abajo. |
| `model` | `string \| null` | Déjalo en `null` para usar el `default_model` del proveedor. Si se indica, se pasa tal cual al proveedor que elija el enrutador; ten cuidado al combinar `model` con `preferred_provider`. |
| `strategy` | `string` | Cualquier nombre de estrategia de `GET /api/strategies`. `auto` ejecuta el detector. |
| `temperature` | `float` | Se pasa al proveedor. Por defecto, 0.7. |
| `max_tokens` | `int \| null` | Se pasa al proveedor si se indica. |
| `stream` | `bool` | Si es `true`, devuelve SSE (ver más abajo). |
| `preferred_provider` | `string \| null` | Fuerza un proveedor concreto. Sigue respetando los límites de peticiones y la salud; si no está disponible, la petición pasa igualmente al respaldo. |
| `fallback` | `bool` | Pon `false` para un único intento, sin cadena. |

Otros campos habituales de los SDK de OpenAI (`tools`, `tool_choice`, `response_format`,
`seed`, `top_p`, `n`, `stop`, `presence_penalty`, `frequency_penalty`,
`logit_bias`, `user`) se aceptan sin dar error, de modo que una carga
estándar del SDK de OpenAI funcione de ida y vuelta. La mayoría se reenvían a los proveedores
compatibles con OpenAI (Groq, Mistral, OpenRouter, NVIDIA); el adaptador de Gemini ignora los
que no entiende. `tool_calls` en los mensajes de assistant y
`tool_call_id` en los mensajes de tool se conservan de extremo a extremo.

**Respuesta sin streaming:**

```json
{
  "id": "freeai-a1b2c3d4e5f6",
  "object": "chat.completion",
  "created": 1712840000,
  "model": "llama-3.3-70b-versatile",
  "provider": "groq",
  "strategy_used": "coding",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "..."}, "finish_reason": "stop"}
  ],
  "usage": {"prompt_tokens": 42, "completion_tokens": 128, "total_tokens": 170},
  "latency_ms": 487,
  "fallback_chain": ["groq"]
}
```

Los campos exclusivos de Fontana (`provider`, `strategy_used`, `latency_ms`, `fallback_chain`) no
existen en la especificación de OpenAI, pero son seguros para cualquier cliente razonable: son simplemente claves extra.

**Respuesta con streaming:**

Pon `stream: true` y recibirás `Content-Type: text/event-stream`:

```
data: {"id":"freeai-…","choices":[{"delta":{"role":"assistant","content":"He"}}],"provider":"groq",…}

data: {"id":"freeai-…","choices":[{"delta":{"role":"assistant","content":"llo"}}],"provider":"groq",…}

data: {"id":"freeai-…","choices":[{"delta":{},"finish_reason":"stop"}],"provider":"groq",…}

data: [DONE]
```

La estructura de cada fragmento replica el formato de streaming de OpenAI. Fontana añade
`provider` y `strategy_used` en cada fragmento para que la interfaz pueda mostrarlos desde el
primer fotograma sin esperar al final.

**Streaming y respaldo:** el respaldo a mitad de stream es imposible: una vez enviado un fragmento
no se puede cambiar de proveedor. Si la primera petición falla *antes* del
primer fragmento, el orquestador pasa al respaldo. Si falla después, el stream
se termina con un evento de error:

```
data: {"error":{"provider":"groq","kind":"server_error","message":"…"}}
data: [DONE]
```

### Peticiones de visión

Fontana admite mensajes multimodales compatibles con OpenAI. Envía las imágenes con el
formato estándar de bloques de contenido:

```json
{
  "messages": [
    {
      "role": "user",
      "content": [
        {"type": "text", "text": "What's in this image?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBOR..."}}
      ]
    }
  ],
  "model": "freeai-vision"
}
```

**Cómo funciona:**

- El orquestador detecta los bloques `image_url` y filtra automáticamente a
  los proveedores con capacidad de visión (actualmente **Gemini** y **OpenRouter**).
- Si usas `strategy: "auto"`, los bloques de imagen se detectan y la estrategia
  `vision` se selecciona automáticamente: no necesitas indicar `model: "freeai-vision"` de forma explícita.
- **Gemini** recibe las imágenes traducidas a su formato nativo (`inlineData` para
  base64, `fileData` para URL HTTP).
- **OpenRouter** recibe el formato multimodal de OpenAI tal cual (funciona con
  modelos de visión como Llama 3.2 Vision, etc.).
- Los proveedores sin soporte de visión (Groq, Mistral, Cohere, NVIDIA) se
  excluyen del conjunto de candidatos cuando hay imágenes.

**Formatos de imagen admitidos:**

| Formato | Ejemplo | Tratamiento por proveedor |
|---|---|---|
| URI de datos en Base64 | `data:image/png;base64,iVBOR…` | Gemini: `inlineData`; OpenRouter: tal cual |
| URL HTTP(S) | `https://example.com/photo.jpg` | Gemini: `fileData` (se descarga en el servidor); OpenRouter: tal cual |

**Error cuando no hay ningún proveedor de visión disponible:**

Si la petición contiene imágenes pero no hay configurado ningún proveedor con capacidad de visión
o ninguno está sano, el orquestador devuelve un error claro:

```json
{
  "detail": {
    "provider": "orchestrator",
    "kind": "client_error",
    "message": "this request contains images but no vision-capable provider is available. Configure a provider with vision support (Gemini, OpenRouter) and ensure it has an API key and the 'vision' tag."
  }
}
```

### Llamadas a herramientas

Los historiales de conversación que incluyen llamadas a herramientas atraviesan Fontana
sin cambios. Un flujo típico de varios turnos tiene este aspecto:

```json
{
  "messages": [
    {"role": "user", "content": "What's the weather in Madrid?"},
    {"role": "assistant", "content": null,
     "tool_calls": [
       {"id": "call_1", "type": "function",
        "function": {"name": "get_weather", "arguments": "{\"city\":\"Madrid\"}"}}
     ]},
    {"role": "tool", "tool_call_id": "call_1", "content": "22°C, sunny"},
    {"role": "user", "content": "And the forecast for tomorrow?"}
  ],
  "model": "freeai-fast",
  "tools": [
    {"type": "function",
     "function": {"name": "get_weather",
                  "parameters": {"type": "object",
                                 "properties": {"city": {"type": "string"}}}}}
  ]
}
```

- `content: null` en un turno de assistant es obligatorio cuando el turno solo emitió
  `tool_calls`. Fontana lo conserva.
- `tool_call_id` vincula un mensaje `role: tool` con el
  `tool_calls[].id` de origen. Lo exige la especificación de OpenAI y aquí se conserva.
- `tools`, `tool_choice` y `parallel_tool_calls` se reenvían a los
  proveedores compatibles con OpenAI (Groq, Mistral, OpenRouter, NVIDIA) y se
  traducen para **Gemini**:
  - las herramientas se convierten en `functionDeclarations` con el JSON Schema
    completo (`parametersJsonSchema`);
  - `tool_choice` se convierte en `toolConfig`;
  - el `thoughtSignature` de Gemini 3 se recuerda por id de llamada y se reenvía, o
    se sustituye por el centinela de omisión de Google cuando se desconoce.

  Cohere todavía no tiene soporte de herramientas en Fontana. Cuando se indica `tools`, se
  **omite**, de modo que las definiciones nunca se descartan en silencio.
- Si ningún proveedor activo puede atender herramientas, el error explica el motivo: o bien qué
  proveedores configurados carecen de soporte de herramientas, junto con la lista de proveedores que
  funcionarían (`client_error`), o bien qué proveedores con soporte de herramientas están
  temporalmente en cuarentena (`rate_limited`). `tool_choice: "none"` desactiva
  este filtro.
- Cuando el modelo llama a una herramienta, la respuesta trae `finish_reason: "tool_calls"`,
  `message.content: null` y `message.tool_calls` con la estructura estándar
  (`arguments` es siempre una cadena JSON).
- Con `stream: true` **y** `tools`, Fontana hace la llamada al proveedor sin
  streaming y reproduce el resultado como eventos `chat.completion.chunk`. Las llamadas
  a herramientas llegan, por tanto, completas y con `index`, desde cualquier proveedor. El streaming
  sin herramientas no cambia.
- Si un modelo de la cadena no puede usar herramientas (por ejemplo, «no endpoints found that
  support tool use» en OpenRouter), se trata como `model_unavailable` y
  se prueba el siguiente modelo del proveedor.

Si no usas llamadas a herramientas, esta sección no te afecta: los mensajes
`{role, content}` normales funcionan como siempre.

### Modelos virtuales

Fontana expone nombres de modelo virtuales que se corresponden con estrategias de enrutado. Úsalos
en el campo `model` como atajo:

| Modelo virtual | Estrategia | Caso de uso |
|---|---|---|
| `freeai-auto` | `auto` | Detección automática según el idioma (por defecto) |
| `freeai-fast` | `fastest` | Latencia mínima |
| `freeai-quality` | `best_quality` | Máxima capacidad |
| `freeai-code` | `coding` | Generación y análisis de código |
| `freeai-reasoning` | `reasoning` | Razonamiento en varios pasos |
| `freeai-cheap` | `cheapest` | Máxima cuota restante |
| `freeai-vision` | `vision` | Solo proveedores con capacidad de imagen |
| `freeai-long` | `long_context` | Ventanas de contexto grandes |

Cuando se usa un modelo virtual, cada proveedor elige su propio modelo por defecto
(por ejemplo, Groq usa `openai/gpt-oss-120b`) y recorre su
cadena del catálogo si hace falta. La respuesta muestra el nombre del modelo virtual en
`model` y el modelo real del proveedor en `real_model`.

**Nombres de modelo que Fontana no sirve.** Los clientes suelen enviar por defecto nombres
de modelos de OpenAI o Anthropic.
- Los nombres propietarios (`gpt-4o`, `gpt-5*`, `o1`/`o3`/`o4*`, `chatgpt-*`,
  `codex*`, `claude-*`, …) se enrutan directamente como `freeai-auto`, porque
  ningún proveedor gratuito los sirve. `openai/gpt-oss-*` es de pesos abiertos y se
  pasa tal cual como modelo real.
- Cualquier otro nombre de modelo se pasa a los proveedores. Si ninguno
  lo reconoce (todos los intentos son `model_unavailable`), la petición se
  reintenta una vez como `freeai-auto` en lugar de fallar.

### Ejemplo con el SDK de OpenAI como sustituto directo

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="fai_…")

# non-streaming
resp = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "hola"}],
    extra_body={"strategy": "coding"},
)

# streaming
for chunk in client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "explain TLS"}],
    stream=True,
    extra_body={"strategy": "reasoning"},
):
    print(chunk.choices[0].delta.content or "", end="", flush=True)

# vision — send an image
import base64
with open("photo.png", "rb") as f:
    b64 = base64.b64encode(f.read()).decode()

resp = client.chat.completions.create(
    model="freeai-vision",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": "Describe this image"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
        ],
    }],
)
print(resp.choices[0].message.content)
```

### `GET /v1/models`

**Autenticación:** clave de cliente.

Catálogo de modelos compatible con OpenAI. Lista los modelos virtuales anteriores
(`freeai-auto`, `freeai-fast`, …). Es útil para los SDK de OpenAI y las aplicaciones de chat que
consultan `/models` al arrancar. Los modelos reales de cada proveedor se listan en
`GET /api/providers/{name}/models`.

```json
{
  "object": "list",
  "data": [
    {"id": "freeai-auto", "object": "model", "created": 0, "owned_by": "freeai", "description": "..."},
    "..."
  ]
}
```

### `GET /v1/models/{id}`

**Autenticación:** ninguna. Devuelve un modelo virtual con la misma estructura, o un 404 para
ids desconocidos.

> **URL base.** Apunta los clientes a `https://<host>/v1`, no al host a secas. Una
> petición a `/models` (sin `/v1`) no es una ruta de la API. Las rutas `/v1/*`
> desconocidas devuelven un 404 con `"code": "unknown_url"` y la lista de rutas
> admitidas.

## Responses API

### `POST /v1/responses`

**Autenticación:** clave de cliente.

La Responses API, más reciente, de OpenAI, para clientes y SDK que usan
`client.responses.create(...)` en lugar de chat completions. Las peticiones se
traducen sobre el mismo orquestador, así que el enrutado, el respaldo, los
enfriamientos por modelo y la analítica de uso se comportan exactamente igual que en `/v1/chat/completions`.
La compatibilidad se prueba contra el SDK oficial de Python de `openai`.

| Campo de la petición | Soporte |
|---|---|
| `model` | modelo virtual (`freeai-auto`, …) o un id de modelo real (se pasa tal cual) |
| `input` | cadena, o una lista de elementos `message` con partes `input_text` / `output_text` / `input_image` (URI de datos); `developer` se asigna a `system`; los elementos `reasoning` se descartan |
| `instructions` | se envía como mensaje de sistema |
| `max_output_tokens`, `temperature` | se asignan (`max_output_tokens` se limita a 32 000) |
| `stream` | secuencia completa de eventos: `response.created` → `response.output_text.delta` … → `response.completed` (`response.failed` en caso de error) |
| `previous_response_id` | admitido. Los turnos se guardan en Postgres (`response_store`) por usuario durante 24 h, así que sobreviven a reinicios y redespliegues. Un id desconocido o caducado devuelve 400, y entonces el cliente debe enviar la conversación completa |
| `store` | `false` evita guardar el turno para `previous_response_id` |
| `strategy`, `preferred_provider` | extensiones de Fontana, igual que en chat |
| `tools` (tipo `function`), `tool_choice`, `parallel_tool_calls` | admitidos. Las herramientas se enrutan a proveedores con soporte de herramientas, consulta [Llamadas a herramientas](#llamadas-a-herramientas) |
| elementos de entrada `function_call` / `function_call_output` | admitidos. Las llamadas consecutivas se fusionan en un único turno de assistant, y las salidas se convierten en mensajes `tool` |
| herramientas integradas (`web_search`, `file_search`, `code_interpreter`, `mcp`, …) | se descartan: ningún proveedor gratuito las ofrece, así que la petición se ejecuta sin ellas |
| elementos de entrada `item_reference` | se resuelven contra elementos que Fontana devolvió o recibió antes (Postgres, por usuario, 24 h). Las referencias desconocidas se descartan; el resultado de una herramienta que se queda sin su llamada se envía entonces como texto plano para que los proveedores no rechacen el historial |
| otros tipos de elemento (`web_search_call`, `computer_call`, …) | se descartan (queda registrado) y el resto de la petición continúa |
| `input_file`, `background` | **no admitidos** → 400 con un mensaje claro |

La respuesta es un objeto `response` estándar. Su `output` contiene un elemento
`message` de assistant y/o un elemento `function_call` por cada llamada a herramienta (`call_id`,
`name`, `arguments`). También incluye `output_text` y `usage`
(`input_tokens` / `output_tokens`). Los errores usan la estructura de OpenAI:
`{"error": {"message", "type", "param", "code"}}`. El streaming con herramientas
reproduce el resultado completo como la secuencia normal de eventos, incluidos
`response.function_call_arguments.delta` / `.done`.
Fontana añade `x_freeai` con `provider`, `real_model`, `fallback_chain` y
`latency_ms`.

```python
from openai import OpenAI
client = OpenAI(base_url="https://<host>/v1", api_key="fai_…")
r = client.responses.create(model="freeai-auto", input="Hola")
print(r.output_text)
r2 = client.responses.create(model="freeai-auto", input="¿Y en inglés?",
                             previous_response_id=r.id)

# function calling
tools = [{"type": "function", "name": "get_weather",
          "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}]
r = client.responses.create(model="freeai-auto", input="Weather in Madrid?", tools=tools)
call = next(o for o in r.output if o.type == "function_call")
r = client.responses.create(model="freeai-auto", tools=tools, previous_response_id=r.id,
                            input=[{"type": "function_call_output",
                                    "call_id": call.call_id, "output": "22°C"}])
print(r.output_text)
```

## Audio

### `POST /v1/audio/transcriptions`

**Autenticación:** clave de cliente. Subida multipart, con la misma estructura que el endpoint de OpenAI.

```bash
curl -X POST http://localhost:8000/v1/audio/transcriptions \
  -H "Authorization: Bearer fai_…" \
  -F "file=@meeting.mp3" \
  -F "model=whisper-large-v3"
```

Actualmente se enruta al Whisper alojado de Groq. El tope del cuerpo es de 25 MB en esta
ruta (frente a 10 MB en chat). Devuelve `{"text": "..."}` si tiene éxito y el
mismo envoltorio de error tipado que chat si falla.

## Embeddings

### `POST /v1/embeddings`

**Autenticación:** clave de cliente (`Authorization: Bearer <client-key>`).

Embeddings de texto compatibles con OpenAI con respaldo multiproveedor. Cuerpo de la petición:

| Campo | Tipo | Obligatorio | Valor por defecto | Notas |
|-------|------|----------|---------|-------|
| `input` | `string \| string[]` | sí | — | Una cadena o una lista; los vectores de la respuesta siguen el orden de la lista. |
| `model` | `string` | no | el del proveedor | Se pasa tal cual al proveedor elegido. **Solo son válidos los nombres de modelo nativos** (ver más abajo). Omítelo para usar el valor por defecto seguro. |
| `preferred_provider` | `string` | no | — | Fuerza un proveedor concreto (p. ej. `"mistral"`). Debe admitir embeddings. |
| `fallback` | `boolean` | no | `true` | Si es `false`, solo se prueba el primer candidato. |

> **No pases nombres de modelo de OpenAI.** `text-embedding-3-small`,
> `text-embedding-3-large` y `text-embedding-ada-002` se reenvían
> literalmente a Mistral/Gemini, que devuelven `400 invalid model`. Usa
> `mistral-embed` (1024 dim) o `gemini-embedding-001` (3072 dim), u omite
> `model` para que cada proveedor use el suyo por defecto. Consulta
> [EMBEDDINGS.es.md § Only these model names are valid](EMBEDDINGS.es.md#-solo-son-válidos-estos-nombres-de-modelo).

La respuesta sigue la estructura de OpenAI:

```json
{
  "object": "list",
  "data": [
    {"object": "embedding", "index": 0, "embedding": [0.014, -0.231, ...]},
    {"object": "embedding", "index": 1, "embedding": [...]}
  ],
  "model": "mistral-embed",
  "provider": "mistral",
  "usage": {"prompt_tokens": 12, "total_tokens": 12},
  "fallback_position": 1
}
```

`provider` y `fallback_position` son extensiones de Fontana (no son de OpenAI). El
cliente oficial de Python de OpenAI ignora los campos desconocidos, así que las llamadas
estándar a `.embeddings.create()` funcionan sin modificaciones.

#### Proveedores admitidos

| Proveedor | Modelo por defecto | Dimensión | Límite de la capa gratuita (2026-05) | ¿Cuenta tokens? |
|----------|---------------|-----------|---------------------------|---------------|
| **Mistral** | `mistral-embed` | 1024 | 1 RPS, ~1B tokens/mes | sí |
| **Gemini**  | `gemini-embedding-001` | 3072 | cuota gratuita por proyecto | no (estimado) |

Puedes forzar un modelo concreto pasando `model`. Mistral acepta cualquiera de
sus modelos de embeddings; Gemini acepta la familia `gemini-embedding-*` (el
prefijo `models/` se añade automáticamente). `text-embedding-004` se cerró
el 2026-01-14.

#### Selección de proveedor

1. Los candidatos se construyen a partir de los proveedores configurados del usuario, intersectados
   con los que implementan `BaseProvider.embed()` (hoy: Mistral, Gemini).
2. Si se indica `preferred_provider`, va primero; si no, la prioridad es
   **mistral → gemini**.
3. Cada candidato reserva capacidad mediante la misma función `freeai_try_reserve`
   que usa chat (RPM/RPD por usuario). Los proveedores sin capacidad se
   omiten y no cuentan como fallos.
4. Ante cualquier fallo específico del proveedor (`server_error`, `network`,
   `rate_limited`, `auth`, `quota_exhausted`, `model_unavailable`) se prueba el siguiente
   candidato. Solo `client_error` detiene el bucle, ya que una petición
   mal formada falla en todas partes.
5. Todos los resultados 2xx/4xx/5xx se escriben en `usage_events` con
   `strategy = "embedding"`, de modo que el panel de analítica muestra el tráfico de embeddings
   junto al de chat automáticamente.

#### Errores

- `400`: entrada vacía, elementos que no son cadenas, o no hay ningún proveedor de embeddings
  configurado para el usuario.
- `401` / `403`: fallo de autenticación del proveedor en el primer intento (no se reintenta).
- `429`: todos los candidatos están limitados por el límite de peticiones o sin capacidad.
- `5xx`: todos los candidatos devolvieron un fallo transitorio; el cuerpo de la respuesta
  incluye `attempts` con diagnósticos por proveedor.

#### Ejemplo: SDK de OpenAI

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="your-client-key")
resp = client.embeddings.create(
    model="mistral-embed",
    input=["hello world", "second document"],
)
vectors = [d.embedding for d in resp.data]
```

#### Ejemplo: curl directo

```bash
curl -X POST http://localhost:8000/v1/embeddings \
     -H "Authorization: Bearer $CLIENT_KEY" \
     -H "Content-Type: application/json" \
     -d '{"input": ["hello world"], "preferred_provider": "gemini"}'
```

> **Ojo:** los embeddings solo son comparables con otros embeddings del
> **mismo modelo**. Si cambias de proveedor (o cambian las dimensiones), tu índice
> de vectores debe reconstruirse. Etiqueta cada vector con el `model` de la respuesta.

## Administración: proveedores

### `GET /api/providers`

**Autenticación:** administrador

Devuelve el estado en vivo de cada proveedor registrado:

```json
[
  {
    "name": "groq",
    "enabled": true,
    "has_key": true,
    "healthy": true,
    "requests_today": 42,
    "requests_this_minute": 3,
    "rpm_limit": 30,
    "rpd_limit": 14400,
    "tpd_limit": 500000,
    "tokens_today": 12340,
    "weight": 1.0,
    "last_error": null,
    "last_latency_ms": 420,
    "latency_ema_ms": 385.2,
    "tags": ["fast", "cheap", "coding", "reasoning"],
    "default_model": "llama-3.3-70b-versatile"
  }
]
```

Campos relacionados con la puntuación: `tpd_limit` (límite de tokens/día), `tokens_today`
(contador incremental, no una consulta sobre `usage_events`), `latency_ema_ms`
(media móvil exponencial, α=0.3, más suave que `last_latency_ms`).

### `PATCH /api/providers/{name}`

**Autenticación:** administrador

Actualiza cualquier subconjunto de la configuración del proveedor. Cualquier campo omitido se deja sin cambios.
Editar **cualquier** campo también restablece la salud (así, un proveedor en cuarentena tiene una
segunda oportunidad después de que rotes su clave).

```json
{
  "api_key": "sk-…",           // pass "" to clear the key
  "enabled": true,
  "weight": 1.5,
  "default_model": "llama-3.1-70b-versatile",
  "rpm_limit": 30,
  "rpd_limit": 14400,
  "tags": ["fast", "cheap"]
}
```

**Respuesta:**

```json
{
  "provider": { /* ProviderStatus shape from GET */ },
  "model_warning": "'llama-3.1-70b-versatile' is not in the known-models list for groq. It may still work — Fontana will pass it through to the provider.",
  "model_suggestions": ["llama-3.3-70b-versatile"]
}
```

La validación del modelo es **blanda**: los modelos desconocidos pasan igualmente. Si el modelo
que escribiste está en la lista de conocidos, `model_warning` y `model_suggestions` están
ausentes o vacíos.

### `POST /api/providers/{name}/reset`

**Autenticación:** administrador

Borra a la fuerza la marca de cuarentena de un proveedor. Es útil cuando una avalancha de 5xx
activó la racha y sabes que el proveedor ya se ha recuperado.

```json
{"ok": true}
```

### `GET /api/providers/{name}/models`

**Autenticación:** administrador

Devuelve la lista estática de modelos conocidos del proveedor:

```json
{
  "provider": "groq",
  "models": [
    {
      "id": "llama-3.3-70b-versatile",
      "context_window": 128000,
      "capabilities": ["chat", "tools"],
      "note": ""
    }
  ]
}
```

Fuente: [known_models.py](../backend/app/providers/known_models.py). No se obtiene en vivo
del endpoint `/models` del proveedor: está curada para que la interfaz tenga algo
estable que mostrar.

## Administración: estrategias

### `GET /api/strategies`

**Autenticación:** administrador

```json
[
  {
    "name": "coding",
    "tags": ["coding", "reasoning"],
    "description": "Tuned for code, tracebacks, refactors.",
    "is_builtin": true
  },
  {
    "name": "my_rag",
    "tags": ["rag", "quality"],
    "description": "Prefer RAG-tuned models with good reasoning",
    "is_builtin": false
  }
]
```

### `POST /api/strategies`

**Autenticación:** administrador. Devuelve 409 si ya existe una estrategia con ese nombre.

```json
{
  "name": "my_rag",
  "tags": ["rag", "quality"],
  "description": "Prefer RAG-tuned models with good reasoning"
}
```

El nombre debe cumplir `^[a-z0-9_]+$` y tener ≤32 caracteres. Las estrategias personalizadas nunca son
`is_builtin`.

### `PATCH /api/strategies/{name}`

**Autenticación:** administrador

Edita las etiquetas y la descripción de cualquier estrategia (personalizada o integrada). La marca `is_builtin`
se conserva: no puedes convertir una integrada en personalizada ni al revés.

```json
{"name": "coding", "tags": ["coding"], "description": "coder only"}
```

El `name` del cuerpo debe coincidir con el de la URL; si no coinciden, se devuelve 400.

### `DELETE /api/strategies/{name}`

**Autenticación:** administrador

Elimina una estrategia personalizada. Intentar eliminar una integrada devuelve 400.

## Administración: configuración

### `GET /api/config`

**Autenticación:** administrador

```json
{
  "default_strategy": "auto",
  "enable_fallback": true,
  "available_strategies": ["auto", "cheapest", "coding", "fastest", …],
  "available_providers": ["groq", "gemini", "mistral", …]
}
```

### `PUT /api/config/strategy`

**Autenticación:** administrador. Devuelve 400 si la estrategia no existe.

```json
{"default_strategy": "coding"}
```

Es la estrategia que se usa cuando un cliente no pasa `strategy` en una petición.
Cada petición individual siempre puede sobrescribirla.

### `PUT /api/config/fallback`

**Autenticación:** administrador

```json
{"enable_fallback": false}
```

Interruptor de emergencia de toda la cadena de respaldo. Úsalo con cuidado: la caída de un único
proveedor se manifestará como 5xx para los clientes hasta que lo vuelvas a activar.

### Ajustes de robustez del respaldo (app_config)

Se guardan directamente en la fila única `app_config`; todavía no hay un endpoint dedicado:
edítalos mediante SQL o un futuro panel de administración. Los valores por defecto cubren la mayoría de las instalaciones.

| Columna | Valor por defecto | Qué hace |
|---|---|---|
| `provider_max_retries` | `1` | Reintentos por proveedor ante errores transitorios (SERVER_ERROR, NETWORK, EMPTY_RESPONSE) antes de pasar al siguiente candidato. Intentos totales por proveedor = `1 + provider_max_retries`. |
| `stream_idle_timeout_s` | `45.0` | Segundos que el orquestador espera entre fragmentos SSE de un proveedor antes de considerar que el stream se ha bloqueado. Activa el respaldo si todavía no se ha enviado contenido al cliente. |
| `request_deadline_s` | `90.0` | Segundos que una petición de chat puede pasar buscando respuesta, sumando todos los proveedores. Después termina con `kind: deadline` (504). `0` = sin límite. Un stream que ya ha empezado no se corta. |
| `circuit_breaker_threshold` | `3` | Fallos consecutivos no benignos (SERVER_ERROR, NETWORK, PARSING, UNKNOWN) que disparan el interruptor para un par `(user_id, provider)`. |
| `circuit_breaker_window_s` | `300` | Ventana deslizante de la racha. Los fallos más antiguos se olvidan para que los tropiezos aislados no se acumulen. |
| `circuit_breaker_base_cooldown_s` | `30` | Primer enfriamiento tras un disparo. |
| `circuit_breaker_max_cooldown_s` | `3600` | Límite superior. El enfriamiento es `min(base * 2^level, max)`, donde `level` aumenta en cada nuevo disparo y se reinicia con un éxito. |

RATE_LIMITED, CLIENT_ERROR, AUTH, QUOTA_EXHAUSTED, MODEL_UNAVAILABLE y
CONTENT_FILTERED son fallos «benignos»: activan el respaldo, pero nunca disparan
el circuit breaker, porque el proveedor en sí está vivo y el problema está en
la petición, la clave, la cuota o el modelo. Algunos de ellos aparcan al proveedor
durante un tiempo (consulta ARCHITECTURE.es.md § Error handling).

### Sobrescritura de reintentos por proveedor (user_providers)

`user_providers.max_retries` (entero que admite nulo) permite que las credenciales de un usuario
para un proveedor usen un presupuesto de reintentos distinto al valor global por defecto.
`NULL` delega en `app_config.provider_max_retries`. Se establece desde la misma interfaz de
administración o SQL que usas para las claves y las sobrescrituras de RPM.

## Administración: analítica

### `GET /api/analytics`

**Autenticación:** administrador

Parámetros de consulta:
- `window_seconds`: entero, 60..604800 (7 días). Por defecto 86400 (24 h).
- `bucket_count`: entero, 1..168. Por defecto 24.

Respuesta:

```json
{
  "window_seconds": 86400,
  "total_calls": 1234,
  "success_calls": 1200,
  "failed_calls": 34,
  "success_rate": 0.9725,
  "p50_latency_ms": 480,
  "p95_latency_ms": 2100,
  "total_tokens": 189340,
  "by_provider": [
    {"provider": "groq", "calls": 900, "success": 890, "avg_latency_ms": 410, "tokens": 140000}
  ],
  "by_strategy": [{"strategy": "auto", "calls": 800}],
  "by_outcome": [{"outcome": "success", "calls": 1200}],
  "time_buckets": [
    {"bucket_start": 1712840000.0, "calls": 42, "success": 40}
  ]
}
```

Todos los agregados se calculan a partir de la tabla `usage_events` en el momento de la consulta
(`PERCENTILE_CONT` para la latencia, cláusulas `FILTER` para los recuentos de éxitos). Incluyen
tanto las peticiones con streaming como las que no lo usan. Ten en cuenta que **las peticiones con streaming
no informan del recuento de tokens**: los proveedores no envían el uso en los fragmentos SSE,
así que `total_tokens` subestima el uso real aproximadamente en proporción a
tu porcentaje de streaming. Consulta [REVIEW.es.md § 2](REVIEW.es.md#2-limitaciones-conocidas).

## Administración: clientes

### `GET /api/clients`

**Autenticación:** administrador

```json
[
  {"name": "web-app", "key_hash": "ab12…", "rpm_limit": 60, "enabled": true}
]
```

Aviso: las claves en bruto **nunca** se devuelven. Solo el hash SHA-256.

### `POST /api/clients`

**Autenticación:** administrador

```json
{"name": "web-app", "rpm_limit": 60}
```

Respuesta (la única vez que verás la clave en bruto):

```json
{
  "name": "web-app",
  "api_key": "fai_DoNotLoseThis_abc123…",
  "key_hash": "ab12…",
  "rpm_limit": 60
}
```

Guárdala de inmediato. Si el usuario la pierde, revócala y crea una nueva:
no hay forma de recuperarla, por diseño.

### `DELETE /api/clients/{key_hash}`

**Autenticación:** administrador

Revoca el cliente. Las aplicaciones que lo usan reciben un 401 en la siguiente petición. Devuelve 404 si el hash
no existe.

## Administración: autenticación (`/api/auth/*`)

Cuentas de usuario basadas en JWT (desde la migración multiusuario). Todos devuelven JSON.

| Método + ruta | Autenticación | Finalidad |
|---|---|---|
| `GET /api/auth/status` | ninguna | Indica si el registro está abierto y si el modo heredado con token de administrador está activo. El frontend lo llama para decidir qué modal mostrar. |
| `POST /api/auth/register` | token de bootstrap (primer administrador) / abierto después si está habilitado | Crea un usuario. La primera llamada también asigna `role=admin`; las siguientes crean cuentas `user`. Está sujeto al advisory lock de la configuración inicial. |
| `POST /api/auth/login` | nombre de usuario + contraseña | Devuelve `{access_token, refresh_token}`. Con límite de peticiones por `(IP, username)`. |
| `POST /api/auth/refresh` | token de refresco (cookie / cuerpo) | Emite un nuevo token de acceso. |
| `POST /api/auth/logout` | token de refresco | Revoca el token de refresco. |
| `GET /api/auth/me` | token de acceso bearer | Devuelve el perfil del usuario actual. |
| `POST /api/auth/migrate-token` | token de administrador heredado | Migración de un solo uso: reclama el token de administrador heredado, crea un usuario JWT y elimina el token. Usa el mismo limitador que `/login`. |

## Administración: configuración inicial (`/api/setup/*`)

Los usa el asistente del primer arranque. El orquestador rechaza el resto de los endpoints de administración
hasta que se completa la configuración inicial.

| Método + ruta | Autenticación | Finalidad |
|---|---|---|
| `GET /api/setup/status` | ninguna | Devuelve `{has_admin, has_master_key, paranoid_mode, ...}`: lo que el frontend necesita para elegir un modal. |
| `GET /api/setup/bootstrap-token` | solo loopback | Entrega el token de bootstrap guardado en disco a un par en `127.0.0.1`/`::1`. Se rechaza en modo paranoico. |
| `POST /api/setup/confirm-master-key` | token de bootstrap | Confirma la clave autogenerada en el modo por defecto, o acepta la clave aportada por quien opera en modo paranoico. |
| `POST /api/setup/first-admin` | token de bootstrap (cabecera `X-Bootstrap-Token`) | Crea el primerísimo administrador (nombre de usuario + contraseña). |
| `POST /api/setup/initial` | token de bootstrap | Flujo heredado de varios pasos (token de administrador + claves de proveedor). Desactivado salvo que `FREEAI_LEGACY_INITIAL_SETUP=true`. |

## Administración: claves de proveedor por usuario (`/api/me/providers/*`)

Cada usuario autenticado tiene sus propias claves de proveedor cifradas (Fernet, clave
maestra en disco). El catálogo de `/api/providers` es el esquema; este endpoint es
donde residen las credenciales.

| Método + ruta | Finalidad |
|---|---|
| `GET /api/me/providers` | Lista la configuración por proveedor del usuario actual (`enabled`, clave enmascarada, límites, peso, modelo por defecto, reintentos máximos). |
| `GET /api/me/providers/catalog` | Los valores por defecto del catálogo (sin secretos): lo que se puede habilitar. Cada proveedor, y cada uno de sus modelos de decisión, lleva `data_use`: `null` o `{"policy": "logged" \| "trains_by_default", "note": "...", "opt_out_url": "https://..." \| null}`. El valor del modelo prevalece sobre el del proveedor. `chat_models_data_use` asocia los ids de los modelos de chat que tienen su propio aviso con el mismo objeto (`nvidia/nemotron-3-ultra-550b-a55b:free` y `nvidia/nemotron-3.5-super-vl:free`, de OpenRouter). |
| `GET /api/me/providers/debug` | Instantánea de diagnóstico (salud, cuarentena, latencia reciente) del usuario actual. |
| `PATCH /api/me/providers/{name}` | Crea o actualiza clave / rpm / rpd / tpd / weight / default_model / max_retries de un proveedor. Enviar `api_key` vuelve a cifrar. |
| `DELETE /api/me/providers/{name}` | Elimina la fila del usuario para ese proveedor. |

## Administración: precios (`/api/pricing/*`)

CRUD sobre la tabla `model_prices` (migración 0020). Todos devuelven JSON y son solo para administradores.

| Método + ruta | Finalidad |
|---|---|
| `GET /api/pricing` | Lista cada par `(provider, model)` con precio. |
| `GET /api/pricing/{provider}/{model:path}` | Una fila. 404 si el par no tiene precio registrado. |
| `PUT /api/pricing/{provider}/{model:path}` | Crea o actualiza `{input_price_per_million_usd, output_price_per_million_usd, currency}`. |
| `DELETE /api/pricing/{provider}/{model:path}` | Devuelve `{"deleted": true}`. 404 si falta la fila. |

`cost_usd` queda fijado en `usage_events` en el momento de la escritura, así que los cambios aquí no
reescriben el historial.

## Administración: usuarios (`/api/users/*`)

Gestión de otras cuentas, solo para administradores.

| Método + ruta | Finalidad |
|---|---|
| `GET /api/users` | Lista todos los usuarios (id, username, role, created_at, número de clientes). |
| `GET /api/users/analytics` | Desglose de uso por usuario para el panel de administración. |
| `DELETE /api/users/{user_id}` | Elimina un usuario; se propaga en cascada a sus tokens de refresco, claves de proveedor y resumen de uso. |
| `POST /api/users/{user_id}/reset-password` | Establece una nueva contraseña (vía de restablecimiento por el administrador). |

## Administración: etiquetas (`/api/tags`)

`GET /api/tags` devuelve el catálogo de etiquetas de capacidad (`fast`, `coding`,
`vision`, …) que anuncian actualmente los proveedores habilitados. Lo usa el
autocompletado del editor de estrategias.

## Administración: estrategias y analítica adicionales

- `POST /api/strategies/preview`: simula la definición de una estrategia contra el
  catálogo de proveedores actual y devuelve la lista ordenada de candidatos sin
  persistir nada. El editor de estrategias lo llama en cada pulsación de tecla.
- `GET /api/analytics/historical`: analítica de ventana larga servida desde
  `usage_daily_rollup` (retención de 730 días) en lugar de `usage_events`. Misma
  estructura que `/api/analytics`, pero barata para ventanas de ≥30 días.

## Decisiones (`/typesafe/v1`)

Pasarela compatible con TypeSafe System One. Mismo formato de transmisión que `api.typesafe.ai`,
así que el SDK oficial funciona contra Fontana cambiando solo la URL base
(`https://<freeai>/typesafe`). Los conceptos (cadena, equivalencia, controles) se
explican en [DECISIONS.es.md](DECISIONS.es.md). Los errores son siempre `{"detail": ...}`.

### `POST /typesafe/v1/systemone`

**Autenticación:** clave de cliente (`Authorization: Bearer <client-key>`) vinculada a un usuario, o
un JWT. Sin contexto de usuario devuelve un `400`.

Cuerpo de la petición (igual que en TypeSafe):

| Campo | Tipo | Obligatorio | Notas |
|-------|------|----------|-------|
| `model` | `string` | no | Elige el modelo principal: vacío / `freeai` / `freeai-decide` (el primer modelo de tu cadena), `jev-latest`, un id canónico (`jev-1.14`, `clef-flash`), un id de ruta de OpenRouter (`cloudflare/clef-flash`: se interpreta como su id canónico, con las rutas gratuitas primero) o `<provider>/<model>` (fija ese proveedor; `openrouter/<route id>` fija la ruta de pago de OpenRouter). |
| `state` | `string \| object \| array` | sí | Sobre qué tratan las preguntas. Nunca se guarda fuera de la carga del trabajo en sombra (se elimina cuando el trabajo se cierra). |
| `questions` | `{id: {type, instructions, criteria}}` | sí | `noul`, `choice` y `score` se pueden normalizar; los demás tipos pasan únicamente al modelo principal. |
| `assets` | `object \| array` | no | Hace que la petición no sea normalizable. |
| `freeai` | `object` | no | Controles, eliminados antes de reenviar nada: `normalize` (por defecto `true`), `fallback` (`approved` por defecto, `none`, `any`), `profile`. |

Los mismos controles se pueden enviar como JSON en la cabecera `X-FreeAI-Decision`; el
cuerpo prevalece campo a campo.

Respuesta `200`:

```json
{
  "model": "clef-flash",
  "answers": {"interest": {"type": "noul", "noul": 0.40}},
  "usage": {"input_tokens": 850, "output_tokens": 0},
  "freeai": {
    "provider": "cloudflare",
    "reference_model": "jev-1.14",
    "normalized": true,
    "fallback_position": 2,
    "maps": {"interest": {"version": 7, "fingerprint": "q_3f9a..."}},
    "raw_answers": {"interest": {"type": "noul", "noul": 0.55}}
  }
}
```

Cabeceras de la respuesta: `X-FreeAI-Provider`, `X-FreeAI-Model`,
`X-FreeAI-Normalized` (`true` / `false`). `freeai.unapproved: true` aparece
cuando `fallback: "any"` permitió responder a un respaldo sin un mapa aprobado.

Errores:

- `400`: el cuerpo no es JSON, la cabecera `X-FreeAI-Decision` o el bloque `freeai`
  no son válidos, `model` es desconocido, o un `CLIENT_ERROR` del proveedor (la propia petición
  es incorrecta, la cadena se detiene).
- `422`: el cuerpo no supera la validación; `detail` es una lista de
  `{loc, msg, type}` como la de FastAPI.
- `503`: nadie pudo responder: `detail` es
  `{"message": "...", "attempts": [{provider, model, error_kind, detail}, ...]}`.
  `attempts` está vacío cuando la cadena no tiene ningún modelo.
- `401` / `429`: autenticación con clave de cliente y límite de peticiones del cliente, como en `/v1/*`.

### `GET /typesafe/v1/models`

**Autenticación:** la misma que arriba.

```json
{
  "models": [
    {"name": "jev-1.14", "description": "Modelo de decisión jev-1.14.", "release_date": "2026-09-15"},
    {"name": "freeai", "description": "Modelo principal configurado en Fontana.", "release_date": "2026-09-15"},
    {"name": "freeai-decide", "description": "Alias de freeai.", "release_date": "2026-09-15"}
  ]
}
```

Lista los modelos canónicos para los que el usuario tiene una ruta con clave utilizable (consulta
[DECISIONS.es.md § The chain](DECISIONS.es.md#la-cadena)), además de los dos alias.

## Administración: decisiones (`/api/decisions/*`)

**Autenticación:** inicio de sesión del panel (JWT). Todo está limitado al usuario con sesión iniciada. Estos
son los endpoints que hay detrás del tipo **DECISION** de la pestaña **Providers**. Los mensajes de error están en inglés.
`{fp}` es la huella de una pregunta (`q_<sha256>`), `{candidate}` el id canónico de un
modelo de respaldo. Los endpoints de pares se miden contra el modelo principal actual del usuario
y devuelven `404` si no hay modelo principal.

### `POST /api/decisions/providers/{name}/test`

Una llamada `noul` real mínima con el modelo por defecto del proveedor y la clave
propia del usuario. `404` si el proveedor no tiene modelos de decisión o no hay clave. La llamada
consume la cuota del proveedor y se registra en `usage_events` con
`strategy = 'decision_test'`; no registra la pregunta ni inicia el
muestreo en sombra (shadow). Un fallo del proveedor **no** es un error HTTP:

```json
{"ok": true, "model": "clef-flash", "latency_ms": 640, "message": "key is valid, model clef-flash answers"}
{"ok": false, "error_kind": "auth", "message": "..."}
```

### `GET /api/decisions/settings`

Los ajustes del usuario, la cadena efectiva y los datos que necesitan las tarjetas:

```json
{
  "shadow_rate": 0.1, "shadow_target": 500, "shadow_maintenance_rate": 0.01,
  "shadow_max_share": 0.5, "shadow_daily_cap": 1000,
  "approve_min_n": 200, "approve_min_rank_corr": 0.8,
  "approve_min_agreement": 0.85, "max_agreement_drop": 0.03,
  "paid_calibration_cap_usd": 0.0,
  "chain": [{"model": "clef-flash", "providers": null}],
  "chain_is_default": true,
  "updated_at": null,
  "routes": [{"model": "clef-flash", "keyed": true,
              "routes": [{"provider": "cloudflare", "model_id": "clef-flash",
                          "keyed": true, "paid": false, "price": 0.0,
                          "data_use": null}]}],
  "usage": {"cloudflare": {"requests": 12, "shadow": 3, "rpd": null,
                           "units": 4210, "shadow_units": 980, "budget": 10000}}
}
```

Cada ruta lleva `data_use`, con la misma forma que en
`GET /api/me/providers/catalog`. Una ruta con `data_use` no nulo (por ejemplo
`openrouter` / `nvidia/nemotron-3.5-decision-8b:free`, `logged`) nunca la usa la
cadena automática por defecto.

`usage` abarca los proveedores de decisión con clave (24 h móviles de peticiones y las
unidades de presupuesto del día UTC).

### `PUT /api/decisions/settings`

Actualización parcial. Todos los campos son opcionales:
`chain` (`[{model, providers}]`), `confirm_principal_change` (bool) y cada
valor escalar anterior (`shadow_rate`, `shadow_target`, `shadow_maintenance_rate`,
`shadow_max_share`, `shadow_daily_cap`, `approve_min_n`,
`approve_min_rank_corr`, `approve_min_agreement`, `max_agreement_drop`,
`paid_calibration_cap_usd`). Devuelve el mismo cuerpo que `GET`.

- `400`: una tasa, proporción o umbral (`shadow_rate`, `shadow_maintenance_rate`,
  `shadow_max_share`, `approve_min_rank_corr`, `approve_min_agreement`,
  `max_agreement_drop`) fuera de 0..1; `paid_calibration_cap_usd` o
  `shadow_daily_cap` por debajo de 0; `shadow_target` o `approve_min_n` por debajo de 1;
  un modelo de la cadena desconocido o repetido, o un modelo sin ruta con clave.
- `409`: la nueva cadena cambia el modelo principal y `confirm_principal_change`
  no es true: `{"message": "...", "approvals_lost": N}`. Una cadena vacía
  restablece el valor automático por defecto.
- `422`: campo desconocido.

Si la cadena guardada está mal formada (editada a mano en la base de datos), `GET`
`/settings` y la pasarela responden `422 malformed decision chain in
settings`; un `PUT` con una `chain` válida la sobrescribe.

### `GET /api/decisions/questions`

Hasta 500 preguntas, las más recientes primero. Cada una tiene `fingerprint`, `short`,
`last_id`, `profile`, `request_count`, `type`, `superseded_by` y, por cada respaldo
de la cadena, `candidates[]`:

```json
{"model": "clef-flash", "status": "calibrando", "n": 162, "version": 3,
 "approved_version": null, "metrics": {"n": 162, "n_holdout": 31, "agreement": 0.9, "mae": 0.04, "rank_corr": 0.86}}
```

`status` es uno de `sin_datos`, `calibrando`, `listo`, `aprobado`,
`suspendido`, `revocado`.

### `GET /api/decisions/questions/{fp}`

Igual que un elemento de la lista, más `instructions`, `criteria` y `cut_points`.
`404` si es desconocida.

### `PUT /api/decisions/questions/{fp}/cut-points`

Cuerpo `{"cut_points": [0.4]}`: uno o más valores estrictamente entre 0 y 1
(ordenados y sin duplicados). Cuentan para `agreement` en las preguntas
`noul`. `400` en cualquier otro caso.

### `GET /api/decisions/pairs/{fp}/{candidate}`

Detalle de un par (pregunta, respaldo): `reference_model`, `versions[]`
(`version`, `n_samples`, `metrics`, `created_at`), `approval` (`state`,
`map_version`, `reason`, `updated_by`, `updated_at`, o `null`), `knots` de la
última versión, `gate_reasons` (por qué la última versión no se puede aprobar;
vacío si se puede) y hasta 300 `points` aleatorios fuera del conjunto de reserva (`{key, x, y}`, x =
respaldo, y = principal) para el gráfico.

Todos los endpoints `/pairs/{fp}/{candidate}...` responden `404` cuando `candidate` no es
un respaldo de la cadena efectiva y el par todavía no tiene muestras, versiones de mapa ni
aprobación.

### `POST /api/decisions/pairs/{fp}/{candidate}/approve`

Cuerpo `{"version": 4}` (opcional, por defecto la última). Devuelve la aprobación.
`409` `{"message": ..., "reasons": [...]}` si no se cumplen los requisitos.

### `POST /api/decisions/pairs/{fp}/{candidate}/suspend`

Cuerpo `{"reason": "..."}`. El respaldo deja de usarse para esa pregunta.
Devuelve la aprobación.

### `POST /api/decisions/pairs/{fp}/{candidate}/revoke`

Cuerpo `{"reason": "..."}`. Devuelve la aprobación.

### `POST /api/decisions/pairs/{fp}/{candidate}/seed-from/{old_fp}`

Copia el último mapa de la huella antigua como versión 1 del nuevo par, con
`n_samples = 0` para que nunca pueda superar los requisitos; no se escribe
ninguna aprobación. Devuelve `{"version": 1}`. `404` si el par antiguo no tiene mapa, `409` si
el nuevo par ya tiene versiones.

### `POST /api/decisions/calibration/batches`

**Cuerpo:** JSONL en bruto (UTF-8), un `{"state": ..., "questions": {...}}` por línea.
Como máximo 1000 líneas y 5 MB (`413` si se supera, antes de analizar); sin líneas vacías; solo `noul`, `choice` y `score`; sin
`assets`. Una sola línea incorrecta rechaza todo el lote: `400` con
`"línea N: ..."`. Devuelve `{"id": 7, "total": 120}` y encola un
trabajo `batch_item` por línea.

### `GET /api/decisions/calibration/batches/{batch_id}`

```json
{"total": 120, "done": 80, "failed": 1, "queued": 39}
```

`404` si el lote no es del usuario.

### `GET /api/decisions/jobs`

Consulta `status` (opcional: `queued`, `running`, `done`, `dead`). Últimos 200 trabajos
del usuario: `id`, `kind` (`shadow`, `batch_item`, `refit`), `status`,
`attempts`, `last_error`, `created_at`.

### `POST /api/decisions/jobs/{job_id}/retry`

Devuelve a la cola un trabajo **`refit`** en estado `dead`. Los trabajos shadow y de lote no se pueden
reintentar (su carga se eliminó): vuelve a enviar el lote. `404` si es desconocido,
`409` si el tipo no es `refit` o no se puede reintentar ahora (no está en `dead`, o existe un
trabajo activo con la misma clave de deduplicación). Devuelve `{"ok": true}`.

## Público

### `GET /api/health`

```json
{ "status": "ok" }
```

Mínimo por diseño: un escáner sin autenticar no debería poder identificar
el despliegue a partir de este endpoint. Los recuentos de la flota están disponibles para los administradores en
`/api/providers` y `/api/analytics`. El frontend usa `/api/setup/status`
y `/api/auth/status` para decidir qué paso de incorporación mostrar.

### `GET /metrics`

Formato de exposición de Prometheus. Sin autenticación: ponlo detrás de una red privada o de una
regla del proxy inverso si te preocupa. Las métricas expuestas se listan en
[ARCHITECTURE.es.md § 5](ARCHITECTURE.es.md#5-observabilidad-de-las-peticiones).

## Lo que el frontend usa realmente

Si estás integrando una interfaz distinta, el conjunto de endpoints que necesitas es:

- **Arranque:** `GET /api/setup/status` (para decidir si mostrar el
  asistente de configuración del primer arranque) y `GET /api/auth/status` (para saber si
  mostrar el inicio de sesión, el registro o la migración)
- **Control de acceso:** `GET /api/providers` (401 → mostrar el modal)
- **Pestaña de proveedores:** `GET/PATCH /api/providers`, `POST /api/providers/{name}/reset`
- **Pestaña de estrategias:** `GET /api/config`, `GET/POST/PATCH/DELETE /api/strategies`, `PUT /api/config/strategy`, `PUT /api/config/fallback`
- **Pestaña de clientes:** `GET/POST/DELETE /api/clients`
- **Pestaña de analítica:** `GET /api/analytics?window_seconds=X&bucket_count=Y`
- **Playground:** `POST /v1/chat/completions` con o sin `stream`
- **Pestaña Providers, tipo DECISION:** `GET/PUT /api/decisions/settings`, `GET /api/decisions/questions`, los endpoints de pares, los lotes de calibración y los trabajos (consulta [Administración: decisiones](#administración-decisiones-apidecisions))

La documentación interactiva de FastAPI en `/docs` es la especificación de referencia: este
documento cubre las superficies que es más probable que use un cliente de terceros.
