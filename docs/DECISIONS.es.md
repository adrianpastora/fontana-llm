[English](DECISIONS.md) | Español

# Modelos de decisión

> Endpoint de decisión compatible con TypeSafe System One, detrás de la misma
> cuota, el mismo respaldo (fallback) y la misma canalización de analíticas que
> el resto de Fontana. Consulta
> [docs/API.es.md § Decisions](API.es.md#decisiones-typesafev1) para la referencia HTTP y
> [docs/API.es.md § Admin — decisions](API.es.md#administración-decisiones-apidecisions)
> para la API del panel. Esta página recoge el modelo conceptual, las
> contrapartidas entre proveedores y las pautas operativas.

## Qué es

Un **modelo de decisión** no escribe texto. Responde preguntas cerradas
(¿cumple los requisitos esta oferta? ¿cuál de estas opciones? ¿qué puntuación
del 1 al 10?) con números entre 0 y 1. La API de TypeSafe System One
(`POST /v1/systemone`) es el formato de referencia: envías un `state` (cadena
de texto, objeto o array) y un conjunto de `questions`, y recibes una respuesta
por pregunta con sus probabilidades.

Fontana sirve ese mismo formato y le añade tres cosas:

1. **Varios proveedores tras un único endpoint**, con claves por usuario,
   cuotas, cuarentena y respaldo, igual que en chat y embeddings.
2. **Una cadena de modelos.** El primer modelo es el *principal*; el resto son
   *respaldos* que pueden responder cuando el principal no tiene cuota o falla.
3. **Mapas de equivalencia.** Cada modelo tiene su propia escala, así que el
   número de un respaldo solo se usa después de que Fontana haya medido, pregunta
   a pregunta, qué significa en la escala del principal y tú lo hayas aprobado.

Las decisiones tienen sus propios contadores de cuota (`kind = 'decision'`),
de modo que el tráfico de decisiones a través de OpenRouter no gasta las 50
peticiones diarias de los modelos `:free` de chat, y una cuarentena en un tipo
no detiene al otro.

### Apuntar el SDK de TypeSafe a Fontana

La API compatible vive bajo el prefijo `/typesafe`, porque `GET /v1/models` ya
está ocupado por el formato de OpenAI. Cambia solo la URL base del SDK y usa una
clave de cliente de Fontana (`fai_...`, la misma que para `/v1/*`) en lugar de
una clave de TypeSafe:

```
base_url = https://<freeai>/typesafe
api_key  = fai_xxxxxxxxxxxx
```

A partir de ahí, el SDK llama a `POST https://<freeai>/typesafe/v1/systemone` y
a `GET https://<freeai>/typesafe/v1/models`. Ejemplo en crudo:

```bash
curl -s https://<freeai>/typesafe/v1/systemone \
  -H "Authorization: Bearer fai_xxxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "freeai",
    "state": "Offer: 40% off a pair of running shoes",
    "questions": {
      "interest": {"type": "noul", "instructions": "Is this offer attractive?"}
    }
  }'
```

El campo `model` elige el principal de esa petición:

| `model` | Principal |
|---|---|
| vacío, `freeai`, `freeai-decide` | El primer modelo de la cadena que configuraste en el panel (o el valor por defecto automático, consulta [La cadena](#la-cadena)). |
| `jev-latest` | El primer modelo `jev-*` de tu cadena, o `jev-1.14` si no hay ninguno. |
| Un id canónico (`jev-1.14`, `clef-flash`, `d1.2`...) | Ese modelo, a través de las rutas **gratuitas** para las que tengas clave. Un modelo sin ruta gratuita en el catálogo (por ejemplo `jev-1.14`) puede usar cualquier ruta para la que tengas clave. Con esta forma nunca se usa la ruta de pago de OpenRouter de un modelo que también tenga una gratuita. |
| Un id de ruta de OpenRouter (`typesafe/jev-1.14`, `cloudflare/clef-flash`, `liquid/d1.2`, `inception/mercury-decide`) | Lo mismo que su id canónico (`jev-1.14`, `clef-flash`, `d1.2`, `mercury-decide`): primero las rutas gratuitas, sin fijar ninguna. `cloudflare/clef-flash` va a la ruta gratuita de Cloudflare cuando tienes su clave. |
| `openrouter/<route id>` (`openrouter/cloudflare/clef-flash`) | Ese modelo, fijado a la ruta de OpenRouter (de pago). Es la forma explícita de elegir OpenRouter desde `model`. |
| `<provider>/<model>` (`cloudflare/clef`, `liquid/d1.3`) | Ese modelo, fijado a ese proveedor directo. |

Cualquier otra cosa devuelve `400 unknown model: ...`.

Los tipos de pregunta admitidos son `noul` (una probabilidad), `choice` (una
probabilidad por opción) y `score` (una probabilidad por nivel, de 1 a 10
niveles). Cualquier otro tipo (por ejemplo `box`) se pasa tal cual al principal
y la petición **no es normalizable**: nunca va a un respaldo y nunca se
convierte. Las peticiones con `assets` tampoco son normalizables.

## Proveedores admitidos

| Proveedor | Modelos (id canónico) | Capa gratuita | ¿De pago? | Límite de preguntas | Campo extra |
|---|---|---|---|---|---|
| `cloudflare` | `clef-flash`, `clef` | 10.000 Neurons/día, sin tarjeta, compartidos entre modelos, se reinicia a las 00:00 UTC | gratuito | 64 | `account_id` |
| `liquid` | `d1.2`, `d1.3`, `d1.3-ultra` | 2 $ de crédito una sola vez al registrarse | el catálogo lo marca como gratuito (consulta la nota) | 128 | ninguno |
| `perplexity` | `pplx-decider-flash-v1.3`, `pplx-decider-v1.3` | ninguna (unos 0,02 $ por millón de tokens) | de pago | ninguno verificado | ninguno |
| `typesafe` | `jev-1.14` | ninguna (0,042 $ por millón de tokens de entrada, prepago) | de pago | ninguno verificado | ninguno |
| `openrouter` | `typesafe/jev-1.14`, `cloudflare/clef-flash`, `liquid/d1.2`, `inception/mercury-decide`, `nemotron-3.5-decision-8b` (ruta `nvidia/nemotron-3.5-decision-8b:free`) | solo Nemotron 3.5 Decision (límites de los modelos gratuitos de OpenRouter) | rutas de pago, salvo Nemotron | ninguno verificado | ninguno (usa tu clave de OpenRouter) |

Notas:

- El catálogo declara `images=False` para todos los modelos de decisión, y las
  rutas que no admiten imágenes se descartan en una petición con `assets`. Hoy
  eso significa que todas las rutas descartan una petición así y acaba en un
  503 cuyos `attempts` dicen "the model does not accept images".
- Liquid: el catálogo no modela el crédito de 2 $ como un saldo. Fontana trata
  las rutas de Liquid como gratuitas (así pueden entrar en las elecciones
  automáticas y en el muestreo en sombra) y no tiene forma de saber cuándo se
  agota el crédito: cuando ocurre, las llamadas fallan como con cualquier otro
  error de proveedor y la ruta pasa a cuarentena. El panel muestra el crédito
  solo como una nota.
- Las rutas de decisión de OpenRouter comparten tu clave y tu tarjeta de
  OpenRouter existentes (`kinds = chat + decision`). Son de pago, salvo
  `nvidia/nemotron-3.5-decision-8b:free`.
- `nemotron-3.5-decision-8b` (NVIDIA, servido por NVIDIA, 131.072 tokens de
  contexto, solo texto) es gratuito a través de OpenRouter, pero NVIDIA
  registra lo que envías a ese endpoint gratuito. Su ruta lleva un aviso de uso
  de datos (consulta [Avisos de uso de datos](#avisos-de-uso-de-datos)), así que
  **nunca se elige automáticamente**: solo se usa si lo pones en tu cadena o lo
  nombras en el `model` de una petición.
- `inception/mercury-decide` es el único modelo que tiene OpenRouter como única
  ruta.

Un modelo es el modelo subyacente con su versión, no la ruta. `jev-1.14` a
través de TypeSafe y `typesafe/jev-1.14` a través de OpenRouter son **el mismo
modelo**: se sustituyen entre sí sin mapa de equivalencia ni aprobación, y en la
respuesta solo cambia `freeai.provider`. Cambiar la versión (`jev-1.13` por
`jev-1.14`) *sí* es un modelo distinto.

### Cómo conseguir cada clave

Todas se añaden en el panel, en **Providers > DECISION > PROVIDERS** (las tarjetas abren
un asistente guiado). El asistente guarda la clave y hace una llamada `noul`
real y mínima para comprobar que funciona
(`POST /api/decisions/providers/{name}/test`), e informa, por ejemplo, de
"key is valid, model clef-flash answers".

**Cloudflare Workers AI (gratuito, sin tarjeta)**
1. Regístrate en <https://dash.cloudflare.com/sign-up>.
2. Abre **Workers AI** y copia tu **Account ID** (también está en la URL del
   panel de Cloudflare).
3. En <https://dash.cloudflare.com/profile/api-tokens> elige **Create Token** y
   usa la plantilla **Workers AI**.
4. Pega el token y el Account ID en el asistente. El Account ID se guarda
   cifrado junto a la clave (`user_providers.extra_encrypted`).

Cloudflare cuenta en Neurons, no en peticiones: 10.000 al día, compartidos entre
modelos, con el día cortado a las 00:00 UTC. Fontana estima el coste a partir del
tamaño de la entrada (`clef-flash` 3.455 Neurons por millón de tokens de
entrada, `clef` 21.818) y lo reserva de forma atómica antes de la llamada;
después lo ajusta al uso real. Una petición que superaría el presupuesto se
salta Cloudflare y prueba con el siguiente candidato.

**Liquid AI (2 $ de crédito una sola vez)**
1. Regístrate en <https://www.liquid.ai/>.
2. Crea una clave de API en la sección de claves de la consola.
3. Pégala en el asistente.

**Perplexity (de pago)**
1. Ve a <https://www.perplexity.ai/account/api> y añade saldo.
2. Crea una clave de API.
3. Pégala en el asistente.

**TypeSafe (de pago, prepago)**
1. Crea una cuenta en <https://typesafe.ai/> y recarga el saldo.
2. Crea una clave de API.
3. Pégala en el asistente.

**OpenRouter** no necesita nada nuevo si ya añadiste tu clave de OpenRouter para
chat: la tarjeta de decisiones dice "usa la clave de OpenRouter que ya tienes".

Notas sobre los adaptadores (qué envía cada uno): TypeSafe y OpenRouter
(`/api/v1/systemone`) reciben el cuerpo tal cual, menos `freeai`. Liquid
renombra `assets` a `images`. Perplexity hace POST a `/v1/decisions`. Cloudflare
hace POST a `/client/v4/accounts/{account_id}/ai/run/@cf/cloudflare/{model}` y
desenvuelve el sobre `result` (`account_id` debe tener 32 caracteres
hexadecimales en minúscula; cualquier otra cosa falla como error de
autenticación antes de enviar ninguna petición). El host y la forma de la
respuesta de Liquid y Perplexity, y el sobre `result` de Cloudflare, están
marcados como suposiciones en el código fuente del adaptador (la especificación
no daba ruta para ellos): ejecuta `scripts/check_decision_providers.py` con una
clave real antes de fiarte de ellos (consulta
[OPERATIONS.es.md](OPERATIONS.es.md#modelos-de-decisión)).

## La cadena

La cadena es una lista ordenada de modelos canónicos, guardada por usuario en
`decision_settings.chain`. El primero es el principal y los demás son
respaldos. Cada entrada puede restringir sus rutas con `providers` (por ejemplo,
solo `["cloudflare"]`).

Edítala en **Providers > DECISION > CHAIN** o con `PUT /api/decisions/settings`. Fontana
valida que todos los modelos sean conocidos, que ninguno se repita y que cada
uno tenga al menos una ruta con una clave que hayas configurado.

**Valor por defecto automático.** Si nunca configuraste una cadena, Fontana usa
una cadena de un solo modelo: el primero, en el orden del catálogo, para el que
tengas una ruta **gratuita** con clave y sin aviso de uso de datos. Un modelo
solo de pago, o uno cuyas únicas rutas gratuitas con clave llevan un aviso de
uso de datos (como `nemotron-3.5-decision-8b`), nunca se elige automáticamente.

**Qué rutas puede usar una entrada de la cadena.** En el orden del catálogo:
primero las rutas gratuitas, luego las de pago, y dentro de cada grupo los
proveedores directos antes que OpenRouter. Una ruta de pago solo se usa cuando
la entrada la nombra en `providers`, o cuando el modelo no tiene ninguna ruta
gratuita en el catálogo (elegiste un modelo solo de pago, como `jev-1.14`). Las
rutas directas de Cloudflare y Liquid son gratuitas, así que el id canónico a
secas (`clef-flash`, `d1.2`) ya llega a ellas. La ruta de pago de esos modelos
es la de OpenRouter. Para usarla, añade `openrouter` a la lista `providers` de
la entrada, o envía `openrouter/<route id>` (`openrouter/cloudflare/clef-flash`)
como `model` (solo para el principal). El id de ruta a secas
(`cloudflare/clef-flash`) se lee como el id canónico y sigue dando prioridad a
las gratuitas. `providers: ["cloudflare"]` o `["liquid"]` solo restringe la
entrada a la ruta directa gratuita. Si no se nombra `openrouter`, un usuario
cuya única clave sea la de OpenRouter y que envíe `model: "clef-flash"` recibe
un `503` con `attempts` vacío.

**Cómo se atiende una petición.**
1. Se validan los controles y el cuerpo (`400`/`422` antes de llamar a ningún
   proveedor).
2. Se resuelve el principal a partir de `model`.
3. Se prueba cada ruta del principal por orden: comprobación de capacidades
   (tipos de pregunta, número máximo de preguntas, imágenes), reserva de cuota,
   llamada al proveedor y validación de la respuesta. Una ruta que falla pasa a
   cuarentena y se prueba la siguiente. Un `CLIENT_ERROR` (la propia petición
   es incorrecta) detiene el bucle y devuelve `400`.
4. Solo cuando se agotan las rutas del principal, y solo para peticiones
   normalizables con `fallback` distinto de `none`, se prueban los respaldos de
   uno en uno. Un respaldo entra únicamente si **todas** las preguntas de la
   petición tienen un mapa de equivalencia aprobado y válido para ese respaldo
   (o con `fallback: "any"`, ver más abajo). Una respuesta siempre viene entera
   de un solo modelo: las preguntas de una misma petición nunca se mezclan
   entre modelos.
5. Si la respuesta de un respaldo no se puede convertir (un fallo
   determinista), las demás rutas de ese mismo respaldo se omiten para esa
   petición.
6. Si nadie responde: `503` con `detail.message` y la lista de `attempts`.

Cambiar el principal deja sin efecto todas las equivalencias del principal
anterior (los mapas se miden contra el principal) y la calibración vuelve a
empezar en sombra. El panel y la API piden confirmación antes (`409` con
`approvals_lost`, salvo que `confirm_principal_change` sea true).

## Equivalencia

Los distintos modelos hablan escalas distintas. Una misma oferta puede recibir
0,40 de un modelo y 0,55 de otro. Usar el número del segundo modelo como si
fuera el del primero cambiaría tus umbrales sin avisar.

> Jev dice 0,40 y Clef dice 0,55 para la misma oferta. Tras ver 412 casos,
> Fontana sabe que el 0,55 de Clef equivale al 0,40 de Jev. Cuando Jev se queda
> sin cuota, responde Clef y tú recibes 0,40, marcado como "convertido".

Ese es el ejemplo que aparece al principio de la pestaña del panel. En términos
de Fontana:

- **Huella de la pregunta.** Una equivalencia solo es válida para la pregunta
  sobre la que se ajustó. La huella es el `sha256` del JSON canónico de
  `{type, instructions, criteria}` (claves ordenadas, espacios en blanco
  colapsados, opciones de `choice` independientes del orden, niveles de `score`
  con el orden preservado). El `id` de la pregunta **no** forma parte de ella: la
  misma pregunta con otro id es la misma pregunta, y dos preguntas distintas con
  el mismo id no lo son. Si cambias el texto, cambia la huella: la pregunta
  empieza de nuevo, sin calibrar y sin respaldos hasta que se vuelva a aprobar.
  El panel enlaza la nueva huella con la anterior que tenga el mismo `id` y
  `profile` ("esta pregunta ha cambiado") y te deja **copiar el mapa antiguo
  como punto de partida** en sombra (`seed-from`), nunca como aprobación: el
  mapa copiado lleva `n_samples = 0`, de modo que no puede cumplir los
  requisitos.
- **Muestras.** Una muestra es un par (respuesta del principal, respuesta del
  respaldo) a la misma pregunta y el mismo `state`. Solo se guardan las
  respuestas, nunca el `state`. El 20 % de las muestras se reserva al azar
  (`holdout`) para medir y no se usa para ajustar. Se conservan las últimas
  5.000 muestras por par.
- **Ajuste.** Regresión isotónica (PAV, Python puro, sin numpy) por pregunta,
  par de modelos y opción. Para `noul`, una curva; para `choice` y `score`, una
  curva por opción o nivel, reescalada para que sumen 1 al aplicarla, con
  `choice`, `score` (como valor esperado) y `confidence` recalculados a partir
  de las probabilidades convertidas. Las curvas son monótonas, así que
  conservan el orden: si el respaldo veía A como más probable que B, después de
  convertir sigue viéndolo así. Las curvas se guardan como puntos de nudo y se
  aplican por interpolación lineal, recortadas a [0, 1].
- **Métricas por versión**, sobre el holdout: `n` (todas las muestras),
  `n_holdout`, `agreement` (en `noul`, la fracción de veces que el principal y
  el respaldo convertido caen en el mismo lado de 0,5 y de cada punto de corte
  que hayas declarado para la pregunta; en `choice` y `score`, la fracción en la
  que coincide la opción ganadora), `mae` (error absoluto medio tras convertir)
  y `rank_corr` (Spearman antes de convertir; si es baja, el respaldo ordena las
  cosas de otra manera y ninguna curva lo arregla).
- **Puntos de corte.** Valores opcionales en (0, 1) por pregunta (por ejemplo
  `0.4`) que cuentan para `agreement` en las preguntas `noul`
  (`PUT /api/decisions/questions/{fp}/cut-points`).

### Requisitos y validez

Para aprobar una equivalencia, la última versión debe cumplir todo lo siguiente:

| Requisito | Por defecto | Ajuste |
|---|---|---|
| muestras `n` | 200 o más | `approve_min_n` |
| `rank_corr` | 0,8 o más | `approve_min_rank_corr` |
| `agreement` | 85 % o más | `approve_min_agreement` |

Por debajo de eso, el botón de aprobar queda desactivado y el panel indica lo
que falta ("38 more samples needed (162/200)"); la API devuelve `409` con
`reasons`.

- Cada ajuste crea una versión nueva en `decision_maps`. Una aprobación
  pertenece al par (huella, principal, respaldo) y queda ligada a la versión
  aprobada.
- Una versión nueva sustituye a la aprobada **automáticamente** solo si sigue
  cumpliendo los requisitos **y** `agreement` no cae `max_agreement_drop`
  (3 puntos por defecto) o más. En caso contrario, la aprobación pasa a estar
  **suspendida** (por `system`, con el motivo) y el respaldo deja de usarse para
  esa pregunta hasta que lo revises.
- Puedes suspender o revocar cualquier par a mano indicando un motivo. Solo se
  usan los mapas `approved`.

### Controles: `X-FreeAI-Decision` y `freeai`

Son opcionales y nunca rompen la compatibilidad. Envíalos como un objeto JSON
en la cabecera `X-FreeAI-Decision`, o en un campo `freeai` del cuerpo (se
elimina antes de reenviar nada). Si están los dos, el cuerpo gana campo a
campo. Los campos desconocidos, los tipos incorrectos o un JSON no válido dan un
`400`, nunca un `500`.

| Campo | Por defecto | Significado |
|---|---|---|
| `normalize` | `true` | Con `false`, la respuesta de un respaldo se sirve en crudo, sin conversión. |
| `fallback` | `approved` | `approved`: solo respaldos con mapas aprobados. `none`: nunca usa respaldos. `any`: deja también que respondan los respaldos **sin** mapas aprobados, sin convertir y marcados como `unapproved`. |
| `profile` | ninguno | Nombre de texto libre para agrupar preguntas en el panel (por ejemplo `product-v2`). |

```bash
curl -s https://<freeai>/typesafe/v1/systemone \
  -H "Authorization: Bearer fai_xxxxxxxxxxxx" \
  -H 'X-FreeAI-Decision: {"fallback":"none","profile":"product-v2"}' \
  -H "Content-Type: application/json" \
  -d '{"model":"freeai","state":"...","questions":{"q":{"type":"noul","instructions":"..."}}}'
```

`normalize: false` no impide que se elija un respaldo: solo se salta la
conversión, de modo que se sirve la respuesta en crudo del respaldo (con
`normalized: false`). Usa `fallback: "none"` para prohibir los respaldos por
completo.

### El bloque `freeai` de la respuesta

La respuesta tiene la forma de TypeSafe (`model`, `answers`, `usage`) más un
bloque `freeai` que los clientes que no lo conocen ignoran. El `model` de primer
nivel es el que respondió de verdad, nunca el solicitado.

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

| Campo | Significado |
|---|---|
| `provider` | La ruta que respondió. |
| `reference_model` | El principal contra el que se midió la petición. |
| `normalized` | `true` si las respuestas se convirtieron mediante mapas. |
| `fallback_position` | Cuántas rutas se probaron antes de esta (0 para la primera que se prueba, que es un backup si el principal no tiene ninguna ruta utilizable). |
| `maps` | Por pregunta, la `version` del mapa y la `fingerprint` usadas (vacío si no se convirtió). |
| `raw_answers` | Las respuestas del respaldo antes de la conversión (`null` si no se convirtió). |
| `unapproved` | Presente y `true` solo cuando `fallback: "any"` dejó responder a un respaldo sin aprobar. |

Para los clientes que descartan los campos que no conocen, lo esencial se envía
también como cabeceras de la respuesta: `X-FreeAI-Provider`, `X-FreeAI-Model` y
`X-FreeAI-Normalized` (`true` o `false`).

Gracias a esto siempre puedes saber **qué modelo respondió y si el valor está
convertido**.

## Proveedores de pago y el tope

Las rutas de pago son `typesafe`, `perplexity` y las rutas de decisión de
OpenRouter. Reglas:

- **Las rutas de pago nunca se usan salvo que el modelo no tenga ruta
  gratuita o que quien llama las nombre de forma explícita.** Nunca entran por
  su cuenta en una cadena: ni en el valor por defecto automático ni en una
  entrada sin lista `providers`, a menos que el modelo no tenga ruta gratuita en
  el catálogo (por ejemplo `jev-1.14`). Nombrar una ruta de pago en el `model`
  de una petición (`openrouter/typesafe/jev-1.14`) o en los `providers` de una
  entrada de la cadena es la elección explícita.
- El tráfico real que envías a un modelo de pago que elegiste se sirve siempre.
- Las tarjetas y las entradas de la cadena muestran una etiqueta "de pago" con
  el precio por millón de tokens de entrada.
- **El muestreo en sombra (shadow) y los lotes solo gastan en una ruta de pago
  si defines un tope mensual.** `paid_calibration_cap_usd` vale `0` por defecto,
  lo que significa nunca. El gasto es la suma de `cost_usd` de los
  `usage_events` con `strategy = 'decision_shadow'` en el mes natural UTC en
  curso. La comprobación se hace sobre la ruta que un candidato usaría de verdad
  (primero las gratuitas), antes de cada candidato, de modo que una llamada
  puede superar el tope en su propio coste.
  - Con el tope en `0`, un respaldo que solo podría ejecutarse en una ruta de
    pago ni siquiera se incluye en un trabajo en sombra.
  - Cuando el gasto del mes alcanza el tope, ese respaldo se omite en el
    trabajo (`skipped: {"<model>": "paid_cap"}`) y los demás respaldos siguen
    ejecutándose.
  - Una ruta de pago sin precio registrado (las rutas de decisión de OpenRouter,
    salvo que añadas uno en la tabla de precios) nunca se usa para calibración:
    su coste se registraría como desconocido y el tope no podría verlo. El
    respaldo se omite con `"paid_unpriced"`.
  - Un elemento de un lote cuyo **principal** solo puede ejecutarse en una ruta
    de pago se aplaza al primer día del mes siguiente ("paid cap reached") mientras
    se alcance el tope, y se cierra como `dead` cuando el tope es `0` o la ruta
    no tiene precio.
- Solo el tráfico de calibración está sujeto al tope. El tráfico real no.

## Avisos de uso de datos

Algunas capas gratuitas permiten al proveedor registrar tus prompts o entrenar
con ellos. El catálogo marca esos proveedores y rutas con una política `data_use`:

| Política | Significado | Etiqueta del panel |
|---|---|---|
| `trains_by_default` | El proveedor puede entrenar con lo que envías salvo que lo desactives. | `trains on your data` |
| `logged` | La capa gratuita registra lo que envías; no envíes datos personales ni confidenciales. | `logged` |

El aviso propio de una ruta prevalece sobre el de su proveedor. Hoy Gemini,
NVIDIA y las rutas gratuitas de Nemotron en OpenRouter son `logged`; Mistral y
Cohere son `trains_by_default`. El asistente de claves muestra el aviso (con un
enlace "Turn it off" cuando el proveedor tiene una página para desactivarlo), y
las tarjetas de proveedor y las filas de la cadena muestran la etiqueta, con la
nota completa al pasar el ratón.

Una ruta de decisión con aviso nunca entra en la cadena automática por defecto.
Sigue funcionando cuando la eliges a mano.

## Muestreo en sombra y lotes

**Sombra (shadow).** Tras una buena respuesta del **principal** (con al menos
un respaldo en tu cadena **configurada**, de modo que el valor por defecto
automático nunca muestrea, y sin `assets`), Fontana puede encolar una copia de la
petición para recoger muestras de los respaldos. Para cada respaldo, de forma
independiente:

- mientras ese respaldo tenga menos de `shadow_target` muestras (500 por
  defecto) para alguna pregunta de la petición: probabilidad `shadow_rate`
  (10 % por defecto);
- cuando todas superen el objetivo: `shadow_maintenance_rate` (1 % por defecto),
  para detectar derivas.

Un trabajo `shadow` cubre todos los respaldos elegidos para esa petición. La
carga del trabajo contiene el `state` y las preguntas del cliente; es el
**único** lugar donde se guarda alguna vez el `state`, y la carga se elimina
cuando el trabajo se cierra. Las preguntas que no son `noul`, `choice` ni
`score` se omiten.

**El tráfico real mantiene la prioridad.** La sombra reserva mediante
`freeai_try_reserve_shadow`, de forma atómica: solo concede si queda una parte
para el tráfico real. Por defecto, la sombra usa como máximo `shadow_max_share`
(50 %) de lo que queda de las peticiones diarias (RPD) o del presupuesto diario
(Neurons), nunca más de `shadow_daily_cap` (1.000) por proveedor y día, y nunca
reserva cuando el proveedor está en cuarentena. Sin cuota, el trabajo se
**aplaza** 15 minutos, no se pierde, y el intento no se gasta. Un trabajo nunca
se aplaza más de 35 días desde que se creó: pasa a `dead` ("deferred too
long") y se elimina su carga.

Las llamadas de sombra y de lotes se registran en `usage_events` con
`strategy = 'decision_shadow'`; el tráfico real, con `strategy = 'decision'`.

**Lotes.** En **Providers > DECISION > SHADOW & BATCHES** puedes subir un archivo JSONL para
calibrar bajo demanda (`POST /api/decisions/calibration/batches`): un
`{"state": ..., "questions": {...}}` por línea, como máximo 1.000 líneas y 5 MB,
UTF-8, sin líneas vacías, solo preguntas `noul`, `choice` y `score`, sin
`assets`. Una línea incorrecta rechaza todo el lote (`400` indicando la línea).
Cada línea se convierte en un trabajo `batch_item`: llama al principal con las
reglas de reserva de la sombra, registra las preguntas del lote (para que
aparezcan en el panel y puedan reajustarse) y después muestrea **todos** los
respaldos de la cadena como un trabajo de sombra (con `source = 'batch'`). El
panel consulta el progreso (`queued`, `done`, `failed`) cada dos segundos.

**Reajustes.** El ajuste es otro trabajo (`refit`). Se programa para un par
cuando han llegado 50 muestras nuevas desde su última versión de mapa, y una vez
por hora para cualquier par que tenga una muestra más reciente que su última
versión. Un índice único sobre el par garantiza que nunca haya dos reajustes
vivos para él.

## El worker

La cola es una tabla de Postgres, `decision_jobs`, sin Redis ni ningún otro
servicio. Los workers reclaman trabajos con `FOR UPDATE SKIP LOCKED`, así que
pueden ejecutarse varios a la vez.

| Concepto | Comportamiento |
|---|---|
| Estados | `queued`, `running`, `done`, `dead` (la purga también cubre un estado `failed`, pero el código nunca lo escribe) |
| Arrendamiento (lease) | 60 segundos, renovado entre candidatos. Un trabajo `running` cuyo lease expiró vuelve a la cola. |
| Reintentos | Espera exponencial `30 * 2^(attempt-1)` segundos, con tope de 3.600. |
| Cola de mensajes fallidos (dead letter) | Tras **5** intentos, el trabajo pasa a `dead` (visible en el panel). Un trabajo cuyo lease expira en su quinto intento también se mata. |
| Aplazamiento | Sin cuota, tope de pago o apagado del worker: vuelve a `queued` sin gastar un intento. |
| Carga (payload) | Se elimina cuando el trabajo se cierra (done o dead). |
| Purga | La purga horaria elimina los trabajos cerrados de más de 7 días. |

**En línea (por defecto).** El propio proceso de la API ejecuta el bucle del
worker (`FREEAI_DECISION_WORKER=inline`).

**Independiente, para escalar.** Define `FREEAI_DECISION_WORKER=off` en la API y
ejecuta uno o más workers con la misma imagen y
`python -m app.decisions.worker`. En `docker-compose.yml` hay un servicio
`freeai-worker` comentado para esto (pon `FREEAI_AUTO_MIGRATE` a `"false"` en
los workers: migra la API). Los workers se detienen con SIGTERM o SIGINT y
devuelven sin gastar un intento cualquier trabajo que hubieran reclamado.
Consulta [OPERATIONS.es.md](OPERATIONS.es.md#modelos-de-decisión).

## El panel

Los proveedores de decisión están en la pestaña **Providers**. Un selector de
tipo arriba (**CHAT** / **DECISION**) elige la vista; el navegador recuerda la
elección. La vista **DECISION** tiene, de arriba abajo:

1. Un texto corto, siempre visible, "WHAT IS THIS?" con el ejemplo de Jev/Clef.
2. **PROVIDERS**: tarjetas solo de proveedores de decisión, con la capa
   gratuita, la etiqueta de pago, la etiqueta de uso de datos si la hay, la
   cuota de hoy (peticiones reales, peticiones en sombra y Neurons donde
   correspondan) y el asistente de claves.
3. **CHAIN**: lista ordenable; el primero lleva la marca "primary". Cambiar
   el principal pide confirmación e indica cuántas aprobaciones se pierden.
4. **QUESTIONS**: una fila por huella (hash corto, último id, perfil, número de
   peticiones, tipo) y, para cada respaldo, su estado: `no data`,
   `calibrating` (n/mínimo), `ready to approve`, `approved vN`, `suspended`
   o `revoked`, con las métricas.
5. **Detalle del par**: la curva de calibración (x = respaldo, y = principal,
   puntos de muestra y curva ajustada), las métricas por versión, los botones
   de aprobar, suspender y revocar (aprobar queda desactivado indicando los
   requisitos que faltan) y los puntos de corte de la pregunta.
6. **SHADOW & BATCHES**: los ajustes de la sombra y la subida de lotes JSONL
   con su progreso, seguidos de **STUCK JOBS** (trabajos atascados y `dead`).

El panel y los mensajes de error de la API están en inglés. Los valores de
estado de un par que devuelve la API (`sin_datos`, `calibrando`, …) son
identificadores y conservan su nombre.

## Resolución de problemas

| Síntoma | Causa / solución |
|---|---|
| `400 unknown model` | `model` no es un alias, un id canónico, un id de ruta ni `<provider>/<model>`. `GET /typesafe/v1/models` lista lo que puedes usar. |
| `503 no decision provider could answer` | Mira `detail.attempts`: cada entrada indica el proveedor, el modelo, el tipo de error y por qué se omitió (sin cuota, presupuesto, capacidad). |
| `503` con `attempts` vacío nada más empezar | No hay nada en la cadena y el valor por defecto no tiene un modelo gratuito con clave: añade una clave o elige un modelo en la cadena. |
| Un respaldo nunca responde | Comprueba el estado de la pregunta en el panel: necesita un mapa aprobado para **todas** las preguntas de la petición, sobre el mismo principal. |
| Una aprobación pasó a `suspendido` | Una versión nueva dejó de cumplir los requisitos o `agreement` cayó 3 puntos o más. El motivo figura en el par. |
| Las muestras de sombra no crecen | El principal debe ser el que responde; revisa los trabajos por aplazamientos "no shadow quota" o "paid cap reached", un resultado con `skipped` `paid_cap` / `paid_unpriced`, y que haya un worker en marcha. |
| `422 malformed decision chain in settings` | La cadena guardada se editó a mano y no es una lista de `{model, providers}`. Guarda una cadena válida en el panel (`PUT /api/decisions/settings`). |
| Trabajos atascados en `dead` | Consulta [OPERATIONS.es.md](OPERATIONS.es.md#trabajos-muertos). |
