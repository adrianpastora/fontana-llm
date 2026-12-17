# Renombrado de marca: FreeAI pasa a Fontana (by Datanodex)

Fecha: 2026-12-17. Diseño corto, aprobado.

## Intención

El producto pasa a llamarse **Fontana**, "by Datanodex", y el repositorio,
**fontana-llm**. Es un cambio de marca, no de interfaz técnica: si algún
sistema ya usa FreeAI, no se puede romper.

## Objetivos

- Todo lo que una persona lee dice Fontana: el panel (logo, título de la
  pestaña, etiquetas al compartir, textos), el título de `/docs` de la API y la
  prosa de toda la documentación en inglés y español.
- El README abre con "Fontana (antes FreeAI)" y explica que los
  identificadores de la API conservan el prefijo `freeai` por compatibilidad.
- LICENSE: `Copyright (c) 2026 Datanodex and Fontana contributors`.
- CHANGELOG: una entrada nueva en `[Unreleased]`; las antiguas no se tocan.

## No objetivos (no cambian)

- Alias de modelo `freeai`, `freeai-*`; cabeceras `X-FreeAI-*`; bloque `freeai`
  de las respuestas.
- Variables de entorno `FREEAI_*`.
- Volúmenes de Docker, métricas de Prometheus, funciones SQL y migraciones,
  nombres de job de Prometheus y Grafana.
- El paquete `backend/app` y los nombres de módulos.
- Claves de `localStorage` (`freeai_theme` y demás).
- El rediseño visual (paso 3 del orden acordado): el logo cambia de texto, no
  de estilo.

En la documentación esos identificadores siguen escritos tal cual, porque son lo
que el usuario debe escribir.

## Antiobjetivos

- Cualquier cliente, script o instalación existente que deje de funcionar.
- Perder datos o preferencias (volúmenes, tema elegido).

## Enfoques

- **A. Solo la marca** (elegido por el usuario): textos visibles y prosa; los
  identificadores no cambian. Rápido y sin roturas.
- B. Marca e identificadores nuevos con los antiguos como alias: coherente, pero
  más trabajo y una doble superficie que mantener.
- C. Renombrado completo sin alias: limpio, pero rompe clientes e instalaciones.

## Decisiones del implementador (aprobadas)

- "Fontana" es el nombre visible; "fontana-llm" es el nombre del repositorio de
  GitHub. El repo se renombra al final, con confirmación explícita justo antes;
  GitHub redirige la URL antigua.
- El aviso del log "FreeAI bootstrap token" pasa a "Fontana bootstrap token", y
  el panel lo nombra igual.
- Las entradas antiguas del CHANGELOG y los documentos de `docs/superpowers/`
  (diseños y planes ya cerrados) no se reescriben.

## Lo que queda al implementador

- Distinguir prosa de identificador en cada aparición (por ejemplo `FreeAI
  routes your prompt` es prosa; `model: "freeai-auto"` es identificador).
- Mantener sincronizadas las parejas `.md` / `.es.md`.
