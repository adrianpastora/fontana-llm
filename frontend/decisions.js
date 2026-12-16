// FreeAI "Decisiones" tab. Loaded after app.js and charts.js; uses window.FreeAI.
// Every server string reaches the DOM through textContent (the `h` helper), never innerHTML.
(function () {
  "use strict";

  const F = () => window.FreeAI;
  const api = (path, opts) => F().adminApi(path, opts);

  const st = {
    built: false,
    settings: null,
    questions: [],
    catalog: [],
    mine: {},
    draft: null,        // editable copy of the chain: [{model, sel: [providers]}]
    dirty: false,
    selected: null,     // {fp, candidate}
    batch: null,        // {id, total, done, failed, queued}
    timer: null,
  };

  // ───────────── small helpers ─────────────

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (["value", "checked", "disabled", "hidden", "textContent"].includes(k)) el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    const add = (kid) => {
      if (kid == null || kid === false) return;
      if (Array.isArray(kid)) kid.forEach(add);
      else el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    };
    kids.forEach(add);
    return el;
  }

  const $ = (id) => document.getElementById(id);
  const mount = (id, ...kids) => $(id).replaceChildren(...kids.flat().filter(Boolean));
  const num = (v, digits = 2) =>
    v == null ? "—" : Number(v).toLocaleString("es-ES", { maximumFractionDigits: digits });
  const pct = (v) => (v == null ? "—" : `${Math.round(v * 100)} %`);
  const dateStr = (s) => (s ? new Date(s).toLocaleString("es-ES") : "—");

  // adminApi throws Error("<status> <body>"); recover status and FastAPI's `detail`.
  function parseErr(e) {
    const m = /^(\d{3}) ([\s\S]*)$/.exec((e && e.message) || "");
    let detail = m ? m[2] : (e && e.message) || "error desconocido";
    if (m) {
      try { detail = JSON.parse(m[2]).detail ?? detail; } catch (_) { /* plain text */ }
    }
    return { status: m ? Number(m[1]) : 0, detail };
  }

  function errText(e) {
    const { detail } = parseErr(e);
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
    if (detail && detail.message) {
      return detail.reasons ? `${detail.message}: ${detail.reasons.join("; ")}` : detail.message;
    }
    return JSON.stringify(detail);
  }

  // Runs `fn`; sends the login modal on an expired session, otherwise shows the error.
  async function guard(fn, errorEl) {
    try {
      return await fn();
    } catch (e) {
      if (e instanceof F().AuthError) { F().showLoginModal(); return undefined; }
      if (errorEl) { errorEl.textContent = errText(e); errorEl.hidden = false; }
      else showError(errText(e));
      return undefined;
    }
  }

  function showError(msg) {
    const el = $("decError");
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function dialog({ title, body, input, confirmLabel }) {
    return new Promise((resolve) => {
      let field = null;
      const close = (ok) => {
        document.removeEventListener("keydown", onKey);
        modal.remove();
        resolve({ ok, value: field ? field.value.trim() : "" });
      };
      const onKey = (e) => { if (e.key === "Escape") close(false); };
      if (input) field = h("input", { type: "text", placeholder: input, "aria-label": input });
      const okBtn = h("button", { class: "primary-button", onclick: () => close(true) }, confirmLabel || "CONFIRMAR");
      const modal = h("div", { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": title },
        h("div", { class: "modal__backdrop", onclick: () => close(false) }),
        h("div", { class: "modal__card" },
          h("h3", null, title),
          ...[].concat(body).map((p) => h("p", null, p)),
          field,
          h("div", { class: "modal__actions" },
            h("button", { class: "ghost-button", onclick: () => close(false) }, "CANCELAR"),
            okBtn)));
      document.body.append(modal);
      document.addEventListener("keydown", onKey);
      (field || okBtn).focus();
    });
  }

  // ───────────── data ─────────────

  async function loadAll() {
    showError("");
    const data = await guard(() => Promise.all([
      api("/api/decisions/settings"),
      api("/api/decisions/questions"),
      api("/api/me/providers/catalog"),
      api("/api/me/providers"),
    ]));
    if (!data) return;
    const [settings, questions, catalog, mine] = data;
    st.settings = settings;
    st.questions = questions;
    st.catalog = catalog.filter((c) => (c.kinds || []).includes("decision"));
    st.mine = {};
    mine.forEach((p) => { st.mine[p.provider_name] = p; });
    if (!st.dirty) st.draft = settings.chain.map((e) => entryDraft(e));
    renderProviders();
    renderChain();
    renderQuestions();
    renderSettings();
    renderBatch();
    await loadJobs();
    if (st.selected) await openPair(st.selected.fp, st.selected.candidate);
  }

  // ───────────── providers ─────────────

  function renderProviders() {
    const usage = st.settings.usage || {};
    mount("decProviders", st.catalog.map((c) => {
      const has = !!(st.mine[c.name] && st.mine[c.name].has_key);
      const u = usage[c.name];
      const tag = F().paidLabel(c);
      const body = [];
      if (c.name === "openrouter") {
        body.push(h("p", { class: "dec-note" }, has
          ? "usa la clave de OpenRouter que ya tienes"
          : "añade tu clave de OpenRouter en la pestaña Proveedores para activar sus rutas de decisión"));
      }
      if (has && u) body.push(usageView(u));
      else if (!has) body.push(h("p", { class: "dec-note" }, "sin clave configurada"));
      if (c.name !== "openrouter" && F().hasGuide(c.name)) {
        body.push(h("button", {
          class: "ghost-button ghost-button--small",
          onclick: () => F().openSetupWizard(c.name),
        }, has ? "CAMBIAR CLAVE" : "AÑADIR CLAVE"));
      }
      return h("div", { class: `provider-card${has ? " is-configured" : " is-disabled"}`, "data-name": c.name },
        h("div", { class: "provider-card__head" },
          h("div", { class: "provider-card__name" }, c.name),
          h("div", { class: "provider-card__status" }, has ? "con clave" : "sin clave")),
        h("div", { class: "provider-card__tags" },
          tag && h("span", { class: "tag tag--paid" }, tag),
          h("span", { class: "tag" }, "decisión")),
        body);
    }));
  }

  function usageView(u) {
    const budget = u.budget != null;
    const used = budget ? u.units : u.requests + u.shadow;
    const limit = budget ? u.budget : u.rpd;
    const shadow = budget ? u.shadow_units : u.shadow;
    const unit = budget ? "unidades" : "peticiones";
    return h("div", null,
      h("div", { class: "dec-note" },
        `hoy: ${num(used, 0)}${limit ? ` / ${num(limit, 0)}` : ""} ${unit} · de ellas ${num(shadow, 0)} en sombra`),
      limit && h("div", { class: "dec-bar" },
        h("i", { style: `width:${Math.min(100, (used / limit) * 100).toFixed(1)}%` })));
  }

  // ───────────── chain ─────────────

  function routesOf(model) {
    const m = (st.settings.routes || []).find((r) => r.model === model);
    return m ? m.routes : [];
  }

  // Same rule as the backend: a model with any free route uses only free ones by default.
  function defaultSel(model) {
    const routes = routesOf(model);
    const anyFree = routes.some((r) => !r.paid);
    return routes.filter((r) => r.keyed && (!anyFree || !r.paid)).map((r) => r.provider);
  }

  function entryDraft(e) {
    return { model: e.model, sel: e.providers == null ? defaultSel(e.model) : [...e.providers] };
  }

  const sameSet = (a, b) => a.length === b.length && a.every((x) => b.includes(x));

  function routeTag(r) {
    return F().paidLabel({ paid: true, decision_models: r.price != null ? [{ price: [r.price] }] : [] });
  }

  function touchChain(fn) {
    fn();
    st.dirty = true;
    renderChain();
  }

  function renderChain() {
    const d = st.draft;
    const inChain = new Set(d.map((e) => e.model));
    const addable = (st.settings.routes || []).filter((r) => !inChain.has(r.model));
    const select = h("select", { "aria-label": "modelo que añadir" },
      addable.map((r) => h("option", { value: r.model, disabled: !r.keyed },
        r.keyed ? r.model : `${r.model} (sin clave)`)));
    const err = h("div", { class: "modal-error", hidden: true });

    const items = d.map((e, i) => h("div", { class: "dec-chain-item" },
      h("div", { class: "dec-row" },
        h("span", { class: "dec-chain-item__name" }, `${i + 1}. ${e.model}`),
        i === 0 && h("span", { class: "tag tag--paid" }, "principal"),
        h("button", { class: "ghost-button ghost-button--small", disabled: i === 0,
          "aria-label": `subir ${e.model}`,
          onclick: () => touchChain(() => d.splice(i - 1, 0, d.splice(i, 1)[0])) }, "↑"),
        h("button", { class: "ghost-button ghost-button--small", disabled: i === d.length - 1,
          "aria-label": `bajar ${e.model}`,
          onclick: () => touchChain(() => d.splice(i + 1, 0, d.splice(i, 1)[0])) }, "↓"),
        h("button", { class: "ghost-button ghost-button--small", "aria-label": `quitar ${e.model}`,
          onclick: () => touchChain(() => d.splice(i, 1)) }, "QUITAR")),
      h("div", { class: "dec-row" }, routesOf(e.model).map((r) => h("label", null,
        h("input", { type: "checkbox", checked: e.sel.includes(r.provider), disabled: !r.keyed,
          onchange: (ev) => touchChain(() => {
            e.sel = ev.target.checked ? [...e.sel, r.provider] : e.sel.filter((p) => p !== r.provider);
          }) }),
        `${r.provider} · ${r.model_id}`,
        r.paid && h("span", { class: "tag tag--paid" }, routeTag(r)),
        !r.keyed && h("span", { class: "dec-note" }, "(sin clave)"))))));

    mount("decChain",
      h("p", { class: "dec-note" }, st.settings.chain_is_default
        ? "Cadena automática. Al guardar se fija la tuya. El primero es el principal: contesta siempre que puede y a él se mide a los demás."
        : "El primero es el principal: contesta siempre que puede y a él se mide a los demás. Las rutas de pago solo se usan si las marcas."),
      d.length ? items : h("p", { class: "dec-note" }, "La cadena está vacía."),
      h("div", { class: "dec-row" }, select,
        h("button", { class: "ghost-button ghost-button--small", disabled: !addable.some((r) => r.keyed),
          onclick: () => {
            if (!select.value) return;
            touchChain(() => d.push({ model: select.value, sel: defaultSel(select.value) }));
          } }, "AÑADIR A LA CADENA")),
      h("div", { class: "dec-row" },
        h("button", { class: "primary-button", disabled: !st.dirty, onclick: () => saveChain(err, false) }, "GUARDAR CADENA"),
        h("button", { class: "ghost-button", disabled: !st.dirty, onclick: () => {
          st.dirty = false;
          st.draft = st.settings.chain.map((e) => entryDraft(e));
          renderChain();
        } }, "DESCARTAR CAMBIOS")),
      err);
  }

  async function saveChain(errEl, confirmed) {
    errEl.hidden = true;
    const chain = st.draft.map((e) => ({
      model: e.model,
      providers: sameSet(e.sel, defaultSel(e.model)) ? null : e.sel,
    }));
    try {
      st.settings = await api("/api/decisions/settings", {
        method: "PUT",
        body: JSON.stringify({ chain, confirm_principal_change: confirmed }),
      });
    } catch (e) {
      if (e instanceof F().AuthError) { F().showLoginModal(); return; }
      const { status, detail } = parseErr(e);
      if (status === 409 && detail && detail.approvals_lost !== undefined) {
        const r = await dialog({
          title: "CAMBIAR EL MODELO PRINCIPAL",
          body: [detail.message,
            detail.approvals_lost === 1
              ? "Se dejará sin efecto 1 aprobación."
              : `Se dejarán sin efecto ${detail.approvals_lost} aprobaciones.`],
          confirmLabel: "CAMBIAR EL PRINCIPAL",
        });
        if (r.ok) await saveChain(errEl, true);
        return;
      }
      errEl.textContent = errText(e);
      errEl.hidden = false;
      return;
    }
    st.dirty = false;
    await loadAll();
  }

  // ───────────── questions ─────────────

  function statusOf(c) {
    const min = st.settings.approve_min_n;
    switch (c.status) {
      case "sin_datos": return { cls: "sin_datos", text: "sin datos" };
      case "calibrando": return { cls: "calibrando", text: `calibrando ${c.n}/${min}` };
      case "listo": return { cls: "listo", text: "listo para aprobar" };
      case "aprobado": return { cls: "aprobado", text: `aprobado v${c.approved_version ?? c.version}` };
      case "suspendido": return { cls: "suspendido", text: "suspendido" };
      case "revocado": return { cls: "revocado", text: "revocado" };
      default: return { cls: "", text: c.status };
    }
  }

  function metricsText(m) {
    if (!m || m.agreement == null) return "";
    return `coincidencia ${pct(m.agreement)} · correlación ${num(m.rank_corr)} · n ${m.n}`;
  }

  function renderQuestions() {
    const cands = st.settings.chain.slice(1).map((e) => e.model);
    if (!st.questions.length) {
      mount("decQuestions", h("p", { class: "dec-note" },
        "Aún no ha llegado ninguna pregunta. Aparecerán cuando alguien llame a /typesafe."));
      return;
    }
    const head = h("tr", null,
      ["Huella", "Último id", "Perfil", "Peticiones", "Tipo", ...cands].map((t) => h("th", null, t)));
    const rows = st.questions.map((q) => {
      const sel = st.selected && st.selected.fp === q.fingerprint;
      return h("tr", { class: `${sel ? "is-selected " : ""}${q.superseded_by ? "is-superseded" : ""}` },
        h("td", { title: q.fingerprint }, h("code", null, q.short)),
        h("td", null, q.last_id, q.superseded_by && h("small", { class: "dec-note" }, " (sustituida)")),
        h("td", null, q.profile || "—"),
        h("td", null, num(q.request_count, 0)),
        h("td", null, q.type),
        cands.map((model) => {
          const c = q.candidates.find((x) => x.model === model);
          if (!c) return h("td", null, "—");
          const s = statusOf(c);
          return h("td", null, h("button", {
            class: "dec-cell", "aria-label": `ver ${model} para ${q.short}`,
            onclick: () => { st.selected = { fp: q.fingerprint, candidate: model }; renderQuestions(); openPair(q.fingerprint, model); },
          }, h("span", { class: `dec-state--${s.cls}` }, s.text), h("small", null, metricsText(c.metrics))));
        }));
    });
    mount("decQuestions", h("div", { class: "dec-table-wrap" },
      h("table", { class: "dec-table" }, h("thead", null, head), h("tbody", null, rows))));
  }

  // ───────────── pair detail ─────────────

  async function openPair(fp, candidate) {
    const box = $("decPair");
    const data = await guard(() => Promise.all([
      api(`/api/decisions/pairs/${encodeURIComponent(fp)}/${encodeURIComponent(candidate)}`),
      api(`/api/decisions/questions/${encodeURIComponent(fp)}`),
    ]));
    if (!data) return;
    const [pair, q] = data;
    const err = h("div", { class: "modal-error", hidden: true });
    const curve = h("div", { class: "chart-card__body", style: "min-height:300px" });
    const latest = pair.versions.length ? pair.versions[pair.versions.length - 1] : null;
    const appr = pair.approval;
    const approvedLatest = appr && appr.state === "approved" && latest && appr.map_version === latest.version;
    const reasons = approvedLatest ? [] : pair.gate_reasons;

    const act = (verb, label) => async () => {
      const r = await dialog({ title: label, body: `Indica el motivo (queda anotado).`, input: "motivo", confirmLabel: label });
      if (!r.ok) return;
      if (!r.value) { err.textContent = "El motivo es obligatorio."; err.hidden = false; return; }
      await guard(async () => {
        await api(`/api/decisions/pairs/${encodeURIComponent(fp)}/${encodeURIComponent(candidate)}/${verb}`,
          { method: "POST", body: JSON.stringify({ reason: r.value }) });
        await reload();
      }, err);
    };
    const approve = () => guard(async () => {
      await api(`/api/decisions/pairs/${encodeURIComponent(fp)}/${encodeURIComponent(candidate)}/approve`,
        { method: "POST", body: JSON.stringify({}) });
      await reload();
    }, err);

    const cutsInput = h("input", {
      type: "text", "aria-label": "cortes",
      value: (Array.isArray(q.cut_points) ? q.cut_points : []).map((c) => num(c)).join("; "),
      placeholder: "p. ej. 0,3; 0,7",
    });
    const cutsMsg = h("div", { class: "dec-note" });
    const saveCuts = () => guard(async () => {
      const cuts = cutsInput.value.split(/[;\s]+/).filter(Boolean).map((s) => Number(s.replace(",", ".")));
      if (!cuts.length || cuts.some((c) => Number.isNaN(c))) throw new Error("400 \"escribe uno o más números entre 0 y 1\"");
      const res = await api(`/api/decisions/questions/${encodeURIComponent(fp)}/cut-points`,
        { method: "PUT", body: JSON.stringify({ cut_points: cuts }) });
      cutsInput.value = res.cut_points.map((c) => num(c)).join("; ");
      cutsMsg.textContent = "Cortes guardados; se aplican en el siguiente reajuste.";
    }, err);

    const state = appr
      ? `${appr.state === "approved" ? "aprobada" : appr.state === "suspended" ? "suspendida" : "revocada"} (v${appr.map_version}${appr.reason ? `, motivo: ${appr.reason}` : ""})`
      : "sin aprobar";

    mount("decPair", h("h3", { class: "dec-h" }, "DETALLE DE LA PAREJA"),
      h("div", { class: "chart-card chart-card--wide" },
        h("h3", { class: "chart-card__title" }, `${candidate} → ${pair.reference_model}`),
        h("p", { class: "dec-note" }, q.instructions || q.last_id),
        h("div", { class: "dec-pair-grid" },
          curve,
          h("div", null,
            h("p", null, "Estado: ", h("b", null, state)),
            h("div", { class: "dec-row" },
              h("button", { class: "primary-button", disabled: reasons.length > 0 || !!approvedLatest, onclick: approve }, "APROBAR"),
              h("button", { class: "ghost-button", onclick: act("suspend", "SUSPENDER") }, "SUSPENDER"),
              h("button", { class: "ghost-button", onclick: act("revoke", "REVOCAR") }, "REVOCAR")),
            reasons.length > 0 && h("div", null,
              h("div", { class: "dec-note" }, "No se puede aprobar todavía:"),
              h("ul", { class: "dec-reasons" }, reasons.map((r) => h("li", null, r)))),
            err,
            versionsTable(pair.versions),
            h("h4", { class: "dec-note" }, "CORTES PARA LA COINCIDENCIA"),
            h("p", { class: "dec-note" }, "Valores entre 0 y 1 separados por «;». El corte 0,5 se usa siempre."),
            h("div", { class: "dec-row" }, cutsInput,
              h("button", { class: "ghost-button ghost-button--small", onclick: saveCuts }, "GUARDAR CORTES")),
            cutsMsg))));
    renderCalibrationCurve(curve, pair.points, pair.knots || {});

    async function reload() {
      await loadAll();
    }
  }

  function versionsTable(versions) {
    if (!versions.length) return h("p", { class: "dec-note" }, "Todavía no hay versiones del mapa.");
    return h("div", { class: "dec-table-wrap" }, h("table", { class: "dec-table" },
      h("thead", null, h("tr", null,
        ["Versión", "Muestras", "Coincidencia", "Correlación", "Error medio", "Creada"].map((t) => h("th", null, t)))),
      h("tbody", null, [...versions].reverse().map((v) => h("tr", null,
        h("td", null, `v${v.version}`), h("td", null, num(v.n_samples, 0)),
        h("td", null, pct(v.metrics.agreement)), h("td", null, num(v.metrics.rank_corr)),
        h("td", null, num(v.metrics.mae, 3)), h("td", null, dateStr(v.created_at)))))));
  }

  // ───────────── shadow settings ─────────────

  const FIELDS = [
    ["shadow_rate", "Muestreo en sombra (%)", 100, "0.1"],
    ["shadow_target", "Objetivo de muestras por pareja", 1, "1"],
    ["shadow_maintenance_rate", "Muestreo de mantenimiento (%)", 100, "0.1"],
    ["shadow_max_share", "Parte máxima de la cuota libre (%)", 100, "1"],
    ["shadow_daily_cap", "Tope diario de llamadas en sombra", 1, "1"],
    ["approve_min_n", "Mínimo de muestras para aprobar", 1, "1"],
    ["approve_min_rank_corr", "Correlación de rangos mínima", 1, "0.01"],
    ["approve_min_agreement", "Coincidencia mínima (%)", 100, "1"],
    ["max_agreement_drop", "Caída máxima de coincidencia (puntos)", 100, "1"],
    ["paid_calibration_cap_usd", "Gasto mensual máximo en rutas de pago (USD)", 1, "0.01"],
  ];

  // Integer-typed settings; everything else is a float regardless of the stored value
  // (JSON 0.0 parses to the JS integer 0, so the value cannot tell us the type).
  const INT_FIELDS = new Set(["shadow_target", "shadow_daily_cap", "approve_min_n"]);
  function settingValue(key, raw, scale) {
    const v = Number(raw) / scale;
    return INT_FIELDS.has(key) ? Math.round(v) : Number(v.toFixed(6));
  }

  function renderSettings() {
    const s = st.settings;
    const inputs = {};
    const msg = h("div", { class: "dw-result", role: "status" });
    const rows = FIELDS.flatMap(([key, label, scale, step]) => {
      inputs[key] = h("input", {
        type: "number", step, min: "0", "aria-label": label,
        value: String(Number((s[key] * scale).toFixed(4))),
      });
      return [h("label", null, label), inputs[key]];
    });
    const save = async () => {
      const body = {};
      FIELDS.forEach(([key, , scale]) => {
        body[key] = settingValue(key, inputs[key].value, scale);
      });
      msg.className = "dw-result";
      msg.textContent = "Guardando…";
      const res = await guard(() => api("/api/decisions/settings", { method: "PUT", body: JSON.stringify(body) }));
      if (res) { st.settings = res; msg.className = "dw-result is-ok"; msg.textContent = "Ajustes guardados."; }
      else { msg.className = "dw-result is-error"; msg.textContent = $("decError").textContent || "No se pudo guardar."; }
    };
    mount("decSettings",
      h("div", { class: "dec-form" }, rows),
      h("p", { class: "dec-note" }, "Con el gasto en 0 la sombra y los lotes nunca usan rutas de pago."),
      h("div", { class: "dec-row" }, h("button", { class: "primary-button", onclick: save }, "GUARDAR AJUSTES")),
      msg);
  }

  // ───────────── batches ─────────────

  function renderBatch() {
    const file = h("input", { type: "file", accept: ".jsonl,.ndjson,.txt,application/x-ndjson", "aria-label": "archivo JSONL" });
    const err = h("div", { class: "modal-error", hidden: true });
    const progress = h("div", { id: "decBatchProgress", "aria-live": "polite" });
    const upload = async () => {
      err.hidden = true;
      if (!file.files.length) { err.textContent = "Elige un archivo .jsonl."; err.hidden = false; return; }
      const body = await file.files[0].text();
      const res = await guard(() => api("/api/decisions/calibration/batches", {
        method: "POST", body, headers: { "Content-Type": "application/x-ndjson" },
      }), err);
      if (res) startPolling(res.id, res.total);
    };
    mount("decBatch",
      h("p", { class: "dec-note" },
        "Una petición por línea, como en /typesafe (máximo 1000 líneas, sin assets). Cada una se contesta con el principal y los suplentes para calibrar."),
      h("div", { class: "dec-row" }, file,
        h("button", { class: "primary-button", onclick: upload }, "SUBIR LOTE")),
      err, progress);
    paintBatch();
  }

  function paintBatch() {
    const el = $("decBatchProgress");
    if (!el || !st.batch) return;
    const b = st.batch;
    const finished = b.done + b.failed;
    el.replaceChildren(
      h("div", { class: "dec-note" },
        `Lote ${b.id}: ${b.done} hechas de ${b.total} · ${b.failed} fallidas · ${b.queued} en cola`
        + (b.queued === 0 ? " · terminado" : "")),
      h("div", { class: "dec-bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(b.total),
        "aria-valuenow": String(finished) },
      h("i", { style: `width:${b.total ? ((finished / b.total) * 100).toFixed(1) : 0}%` })));
  }

  function stopPolling() {
    if (st.timer) { clearInterval(st.timer); st.timer = null; }
  }

  function startPolling(id, total) {
    stopPolling();
    st.batch = { id, total, done: 0, failed: 0, queued: total };
    paintBatch();
    const tick = async () => {
      let b;
      try { b = await api(`/api/decisions/calibration/batches/${id}`); }
      catch (e) { stopPolling(); showError(errText(e)); return; }
      if (!st.batch || st.batch.id !== id) return;
      st.batch = { id, ...b };
      paintBatch();
      if (b.queued === 0) { stopPolling(); loadAll(); }
    };
    tick();
    st.timer = setInterval(tick, 2000);
  }

  // ───────────── dead jobs ─────────────

  async function loadJobs() {
    const jobs = await guard(() => api("/api/decisions/jobs?status=dead"));
    if (!jobs) return;
    if (!jobs.length) {
      mount("decJobs", h("p", { class: "dec-note" }, "No hay trabajos atascados."));
      return;
    }
    const err = h("div", { class: "modal-error", hidden: true });
    const retry = (j) => async () => {
      await guard(async () => {
        await api(`/api/decisions/jobs/${j.id}/retry`, { method: "POST" });
        await loadJobs();
      }, err);
    };
    mount("decJobs", h("div", { class: "dec-table-wrap" }, h("table", { class: "dec-table" },
      h("thead", null, h("tr", null, ["Id", "Tipo", "Intentos", "Último error", "Creado", ""].map((t) => h("th", null, t)))),
      h("tbody", null, jobs.map((j) => h("tr", null,
        h("td", null, j.id), h("td", null, j.kind), h("td", null, j.attempts),
        h("td", null, j.last_error || "—"), h("td", null, dateStr(j.created_at)),
        h("td", null, j.kind === "refit"
          ? h("button", { class: "ghost-button ghost-button--small", onclick: retry(j) }, "REINTENTAR")
          : h("span", { class: "dec-note" }, "vuelve a subir el lote"))))))), err);
  }

  // ───────────── public API ─────────────

  function init() {
    if (!st.built) {
      st.built = true;
      $("decRefresh").addEventListener("click", () => loadAll());
      document.addEventListener("freeai:decision-provider-saved", () => {
        if ($("decPair").closest(".panel--active")) loadAll();
      });
    }
    if (st.batch && st.batch.queued > 0 && !st.timer) startPolling(st.batch.id, st.batch.total);
    return loadAll();
  }

  // Leaving the tab stops the batch polling; init() resumes it.
  function leave() { stopPolling(); }

  window.FreeAIDecisions = { init, leave };
})();
