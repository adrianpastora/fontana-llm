# Nemotron 3.5 Decision gratis y aviso de uso de datos — diseño

Fecha: 2026-12-16 · Estado: borrador para aprobar · Tamaño: cambio pequeño

## Qué y por qué

1. **Nemotron 3.5 Decision gratis.** NVIDIA lanzó Nemotron 3.5 Decision, un
   modelo abierto de 8B que hace lo mismo que Jev: recibe las opciones y
   devuelve la probabilidad de cada una. OpenRouter lo sirve gratis como
   `nvidia/nemotron-3.5-decision-8b:free` (solo lo sirve NVIDIA). Sería la
   primera ruta de decisión gratuita de OpenRouter en el catálogo; hoy las
   que tenemos son de pago (OpenRouter ofrece otras gratis que no están en el
   catálogo).
2. **Aviso de uso de datos.** Algunos proveedores entrenan con tus datos por
   defecto (por ejemplo, Mistral gratis) y otros registran el uso en la capa
   gratis (Nemotron gratis: NVIDIA pide no enviar datos personales ni
   confidenciales). Al configurar uno de ellos, el panel debe avisar y, si se
   puede, decir dónde desactivarlo.

## Objetivos

- La ruta gratis de Nemotron entra en el catálogo de decisiones, con nombre
  canónico propio, y la cadena de decisiones puede usarla.
- El catálogo dice, por proveedor y, si hace falta, por modelo, qué hace con
  tus datos.
- El asistente de claves muestra el aviso antes de guardar y la tarjeta del
  proveedor lleva una marca. La vista DECISION avisa también cuando un modelo
  con aviso (Nemotron gratis) está en la cadena.

## Fuera de alcance

- NVIDIA como proveedor directo de decisiones (build.nvidia.com). Queda
  pendiente que el usuario compruebe con su cuenta si la clave de NVIDIA da
  este modelo.
- Bloquear proveedores por su política de datos. Eso es el modo RGPD, un
  trabajo posterior que reutilizará este campo.
- Traducir los avisos al español. Llegará con el rediseño y el i18n; por
  ahora el panel sigue en inglés.

## Enfoques considerados

- **A. Campo `data_use` en el catálogo (elegido por el usuario).** Un solo
  sitio para el dato, revisado con la misma fecha `verified` que el resto de
  la entrada; llega al panel por la lista de proveedores, sirve para avisar
  de un modelo concreto y lo reutiliza el modo RGPD.
- **B. Texto en las guías de `app.js`.** Más rápido, pero repite información
  del catálogo y no puede avisar de un modelo concreto dentro de OpenRouter.

## Diseño

**Catálogo (`backend/app/providers/catalog.py`).**

- Nuevo dataclass congelado `DataUse` con:
  - `policy`: `"trains_by_default"` (entrena salvo que lo desactives) o
    `"logged"` (la capa gratis registra el uso y no se puede desactivar);
  - `note`: una frase para el usuario, en inglés;
  - `opt_out_url`: dónde se desactiva, o `None` si no se puede.
- Campo `data_use: Optional[DataUse] = None` en `CatalogProvider` y en
  `CatalogModel`. El del modelo manda sobre el del proveedor.
- Nueva ruta en `openrouter`:
  `CatalogModel("nvidia/nemotron-3.5-decision-8b:free", capabilities=("decision",),
  auto_fallback=False, price=(0.0, 0.0), canonical="nemotron-3.5-decision-8b",
  decision=DecisionSpec(...), data_use=DataUse("logged", ...))`.
  Sin `paid=True`: es gratis y el orden «gratis primero» la probará antes
  que las rutas de pago del mismo modelo (hoy no hay otras).
- Se sube `CATALOG_VERSION` y `scripts/check_catalog.py` sigue pasando.

**Elección automática (decisión del usuario).** Cuando la cadena de
decisiones está vacía, FreeAI elige el primer modelo con una ruta gratis con
clave (`router_core.default_chain`). Una ruta con `data_use` (efectivo, del
modelo o heredado del proveedor) **no cuenta** para esa elección: Nemotron
gratis solo se usa si el usuario lo añade a mano a la cadena, después de ver
el aviso. Quien solo tiene clave de OpenRouter sigue sin cadena automática,
como hoy. La cadena de chat no cambia.

**API.** `_catalog_info` (`user_provider_repo.py`, servido por
`/api/me/providers/catalog`) añade `data_use` del proveedor y `data_use` en
cada entrada de `decision_models`. Las rutas de `GET /api/decisions/settings`
(`_route_view`) también lo llevan. Los campos son nuevos y opcionales: los
clientes existentes no se rompen.

**Panel.**

- Asistente de claves (chat y decisión): si el proveedor tiene `data_use`,
  un aviso visible encima del botón de guardar, con la nota y el enlace
  para desactivarlo cuando exista.
- Tarjeta de proveedor: una marca corta («trains on your data» o
  «logged») con la nota como texto de ayuda.
- Vista DECISION > CHAIN: los modelos con `data_use` llevan la misma marca.

**Documentación.** `docs/DECISIONS.md` y su gemelo `.es.md` (nueva ruta y
aviso), `docs/API.md` y `.es.md` (campo nuevo), y CHANGELOG en Unreleased.

**Pruebas.** Tests del catálogo (la ruta existe, es gratis, su canónico
resuelve y `data_use` se hereda del proveedor salvo que el modelo lo
sobrescriba) y de la lista de proveedores (el campo llega en la respuesta).

## Lo que se comprueba al implementarlo

En la documentación oficial, antes de escribir los datos:

- Que Nemotron 3.5 Decision responde por `/api/v1/systemone` como las demás
  rutas de decisión de OpenRouter, y sus límites: tipos de pregunta, número
  máximo de preguntas e imágenes. Si no se puede confirmar un límite, queda
  en `None` («sin límite verificado»), como ya hace el catálogo.
- La política de datos de cada proveedor del catálogo (groq, gemini,
  mistral, cloudflare, liquid, perplexity, typesafe, openrouter, cohere,
  nvidia). Solo se marca un proveedor cuando su documentación lo dice.
  Candidatos: Mistral gratis y Gemini gratis.
- Si Nemotron no respondiera por `/systemone`, se para y se consulta al
  usuario: haría falta un adaptador distinto.

## Datos comprobados (2026-12-16)

**Nemotron 3.5 Decision 8B (`:free`).**

- Lo sirve solo NVIDIA (endpoint `nvidia/nvfp4`, precio 0). La versión de pago la sirve DeepInfra.
- Contexto de 131 072. Entrada solo texto, así que `images=False`.
- Tipos de pregunta: noul, choice y score, sin box. No hay número máximo de preguntas publicado, así que `max_questions=None`. Con esto vale `DecisionSpec()` por defecto.
- Fuentes:
  - [modelos de decisión de OpenRouter](https://openrouter.ai/api/v1/models?output_modalities=decisions)
  - [endpoints del modelo](https://openrouter.ai/api/v1/models/nvidia/nemotron-3.5-decision-8b:free/endpoints)
  - [página del modelo](https://openrouter.ai/nvidia/nemotron-3.5-decision-8b:free)
  - [blog de NVIDIA](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-decision-brings-fast-accurate-decisions-to-ai-agents/)

**`/systemone`.**

- El esquema de [System One](https://openrouter.ai/docs/api/api-reference/systemone/submit-a-system-one-request.md) acepta cualquier `model` de texto.
- Ya llamamos por ahí a rutas que no son de TypeSafe (cloudflare/clef-flash y liquid/d1.2).
- Todos los modelos de decisión anuncian `/api/v1/decisions` por igual.
- No se ha probado en vivo porque no hay clave de OpenRouter. Lo comprueba `scripts/check_decision_providers.py` cuando la haya.

**Aviso de NVIDIA en la capa gratis**, en la página del modelo:

> For the free endpoint, please do not upload any confidential information
> or personal data […]. Your use is logged for security purposes and to
> improve NVIDIA products and services.

Política: `logged`, sin forma de desactivarlo. OpenRouter lo etiqueta «Privacy: Trains». Seguimos el texto de NVIDIA porque es el oficial. El mismo aviso aparece en `nvidia/nemotron-3-super-120b-a12b:free`, la ruta de chat que ya está en el catálogo, así que esa ruta se marca igual a nivel de modelo. La cadena de chat no cambia.

**Proveedores.**

| Proveedor | Marca | Fuente oficial |
|---|---|---|
| gemini | `logged`: la capa gratis se usa para mejorar productos, la revisan personas y no hay opt-out | [Gemini API terms](https://ai.google.dev/gemini-api/terms) («Do not submit sensitive, confidential, or personal information to the Unpaid Services») |
| mistral | `trains_by_default`, se puede desactivar | [Mistral help: training](https://help.mistral.ai/en/articles/347617-do-you-use-my-user-data-to-train-your-artificial-intelligence-models), [opt-out](https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training) |
| cohere | `trains_by_default` en claves de prueba, sin opt-out para ese plan | [Cohere privacy](https://cohere.com/privacy) («We may use this input and output data to conduct research and development») |
| nvidia | `logged`: los términos de prueba de la API permiten usar el contenido para mejorar servicios y modelos | [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) |
| groq, cloudflare, perplexity, typesafe, openrouter | sin marca: no entrenan con los datos de la API | [Groq](https://console.groq.com/docs/your-data), [Cloudflare](https://developers.cloudflare.com/workers-ai/platform/data-usage/), [Perplexity](https://docs.perplexity.ai/guides/privacy-security), [TypeSafe](https://www.typesafe.ai/privacy), [OpenRouter](https://openrouter.ai/privacy) |
| liquid | sin marca: la documentación se contradice (los endpoints estándar pueden guardar datos para mejorar, los de pago son ZDR) | [Liquid: your data](https://docs.liquid.ai/api/guides/your-data) |
