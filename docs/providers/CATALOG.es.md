[English](CATALOG.md) | Español

# Catálogo de proveedores: cómo mantener al día las capas gratuitas

Las API de LLM gratuitas cambian constantemente. Los modelos se retiran cada
pocos meses y los planes gratuitos cambian sus condiciones (Cerebras empezó a
exigir tarjeta en julio de 2026, OpenRouter rota sus modelos `:free`). Fontana
concentra en un único archivo todo lo que depende de ese cambio constante y
está diseñado para seguir funcionando mientras ese archivo esté desactualizado.

## Dónde está cada cosa

| Qué | Dónde |
|---|---|
| Modelo por defecto, modelos de respaldo, modelos retirados, límites, etiquetas, nota de la capa gratuita, precios iniciales | `backend/app/providers/catalog.py` |
| Formato de comunicación de cada proveedor | `backend/app/providers/*_provider.py` |
| Pasos del asistente de configuración (enlaces de registro, texto de las capturas) | `frontend/app.js` → `PROVIDER_GUIDES` |

`KNOWN_MODELS` (desplegable de modelos) y `DEFAULT_PROVIDERS` (datos iniciales
de la BD) se derivan del catálogo. No los edites directamente. El panel también
lee del catálogo la nota de la capa gratuita (`GET /api/me/providers/catalog`).

## Cómo se las arregla Fontana cuando el catálogo está desactualizado

1. **Respaldo de modelo dentro de un proveedor.** Cuando un modelo responde
   como retirado o desconocido (`model_unavailable`: 404, 410, `model_not_found`,
   `decommissioned`, "end of life", `limit: 0` de Gemini, …), el orquestador prueba el
   siguiente modelo del catálogo de ese proveedor antes de pasar a otro
   proveedor. Un modelo que el cliente haya indicado de forma explícita nunca
   se sustituye.
2. **Memoria de modelos caídos.** Un modelo que ha respondido
   `model_unavailable` se omite durante 6 h, de modo que las peticiones
   posteriores no pagan una llamada fallida por él.
3. **Respaldo de proveedor ante errores propios del proveedor.** Una clave
   incorrecta (`auth`, cuarentena de 24 h), los créditos agotados
   (`quota_exhausted`: 402 o 429 mensual → 6 h, 429 diario → 1 h), un 429 normal
   (Retry-After o 60 s) y la desaparición de todos los modelos
   (`model_unavailable`, 1 h) pasan todos al siguiente proveedor. Un 4xx
   normal (`client_error`) también activa el respaldo; la cadena solo se
   detiene cuando dos proveedores rechazan la petición. Guardar una clave o un
   modelo nuevos en el panel levanta la cuarentena.
4. **Visibilidad.** Cada acierto sobre un modelo retirado registra
   `model unavailable — update app/providers/catalog.py` e incrementa el
   contador de Prometheus
   `freeai_provider_model_unavailable_total{provider,model}`. Un ritmo distinto
   de cero indica que el catálogo necesita una actualización.

## Cómo se gestionan los límites de peticiones y las cuotas

Fontana mantiene en marcha cada petición pasando al siguiente modelo o
proveedor antes de que un límite se convierta en una petición fallida:

| Capa | Dónde | Qué ocurre |
|---|---|---|
| RPM / RPD locales | `freeai_try_reserve` (Postgres, atómico) | Un proveedor que ha alcanzado su `rpm_limit` / `rpd_limit` se omite sin llamarlo. |
| Tokens diarios | `tpd_limit` frente a `tokens_today` | Un proveedor que ha superado su presupuesto diario de tokens se omite sin llamarlo. Con `quota_scope="model"` el presupuesto se aplica a cada modelo (últimas 24 h de `usage_events`) y solo se omiten los modelos agotados. |
| Cabeceras de respuesta | `x-ratelimit-remaining-*` en las llamadas correctas | `remaining = 0` enfría el modelo (o la clave entera) hasta el reinicio notificado, así que la *siguiente* petición va a otro sitio en lugar de ganarse un 429. |
| 429 / cuota del proveedor | clasificación de errores | El tiempo de espera sale de `Retry-After`, de las cabeceras `x-ratelimit-reset-*` o del `retryDelay` de Gemini. |

Cada proveedor del catálogo declara un `quota_scope`:

- `"model"` (Groq, Gemini, NVIDIA). Cada modelo tiene su propio cubo.
  Un 429 o una cuota diaria en un modelo enfría **ese modelo** y se prueba el
  siguiente modelo del proveedor. El proveedor solo se aparta cuando todos sus
  modelos están enfriándose.
- `"key"` (OpenRouter, Mistral, Cohere). Un cubo por cuenta.
  Un 429 aparta al proveedor entero y se prueba el siguiente proveedor. Un 402
  se trata siempre por clave. La excepción es un 429 de OpenRouter que
  retransmite la limitación de quien aloja el modelo ("Provider returned
  error"): solo enfría ese modelo.

Hay otros dos fallos, que no son cuotas, que también se resuelven sin esperar:

- Un modelo **saturado** (503, "high demand") pasa directamente al siguiente
  modelo del proveedor, sin enfriamiento. El último modelo que quede recibe el
  reintento habitual.
- Un **timeout** no se reintenta en el mismo proveedor; la petición pasa al
  siguiente.

Los enfriamientos se guardan en memoria por `(user, provider, model)`. Vigila
`freeai_provider_model_cooldowns_total{provider,reason}`, donde `reason` es uno
de `unavailable`, `rate_limited`, `quota` o `headers`. Al añadir un proveedor,
define `quota_scope` a partir de la documentación de sus límites de peticiones;
si tienes dudas, deja el valor por defecto `"key"`, que es la opción
conservadora.

## Procedimiento de actualización

1. Comprueba el catálogo con las listas de modelos reales:

   ```bash
   # OpenRouter and NVIDIA lists are public; the rest need a key
   GROQ_API_KEY=... GEMINI_API_KEY=... MISTRAL_API_KEY=... \
   COHERE_API_KEY=... \
   python scripts/check_catalog.py
   ```

   Termina con código 1 si un modelo del catálogo ya no existe. En el caso de
   OpenRouter, además lista los modelos `:free` que el catálogo aún no
   incluye.
2. Edita `backend/app/providers/catalog.py`:
   - mueve los modelos caídos a `retired_models` y elige sustitutos;
   - vuelve a comprobar los límites y el texto de `free_tier` con la propia
     página de límites de peticiones del proveedor, y actualiza `verified`;
   - sube `CATALOG_VERSION` a la fecha de hoy.
3. Ejecuta `python -m pytest backend/tests/test_provider_catalog.py`.
4. Despliega o reinicia. Al arrancar, `ConfigRepository.sync_catalog()` detecta
   la nueva versión y:
   - sobrescribe las filas del catálogo (modelo por defecto, límites, peso, etiquetas);
   - inserta filas para los proveedores nuevos;
   - borra las sobrescrituras de `default_model` por usuario que apunten a un modelo retirado;
   - inserta precios iniciales para los modelos que no tengan ninguno (los
     precios editados por el administrador se conservan).

   No se necesita ninguna migración. Las ediciones del administrador sobre las
   filas del catálogo se conservan hasta el siguiente cambio de versión.

Repite el paso 1 al menos una vez al mes. El script avisa cuando el catálogo
tiene más de 60 días.

## Eliminar un proveedor

1. Borra su entrada `CatalogProvider` y añádela a `RETIRED_PROVIDERS` con el
   motivo. Después elimina el adaptador, la entrada del registro, el fetcher de
   `check_catalog.py` y las entradas de `PROVIDER_GUIDES` / `_pwProviderOrder`
   en el frontend.
2. Sube `CATALOG_VERSION`. En el siguiente arranque, `sync_catalog()` borra la
   fila del proveedor, sus estadísticas de salud y la clave guardada de cada
   usuario para ese proveedor (`ON DELETE CASCADE`). Las filas históricas de
   `usage_events` y `model_prices` se conservan.

## Añadir un proveedor

1. Si habla el formato de comunicación de OpenAI, crea una subclase de
   `OpenAICompatibleProvider` con `name` y `BASE_URL` (mira
   `nvidia_provider.py`). En caso contrario, implementa `complete()` /
   `stream()` y lanza los errores a través de `_raise_for_status`, para que se
   clasifiquen igual que los de cualquier otro proveedor.
2. Regístralo en `providers/__init__.py`, añade una entrada `CatalogProvider`
   (con el `quota_scope` correcto) y añade un fetcher en
   `scripts/check_catalog.py`.
3. Añade una entrada en `PROVIDER_GUIDES` y un hueco en `_pwProviderOrder` de
   `frontend/app.js`.
4. Si sus claves tienen un prefijo reconocible, añádelo a `_SECRET_PATTERNS` en
   `providers/base.py`.
5. Sube `CATALOG_VERSION`.
