// InvoiceFlow front end: plain JS, no build step.
const STAGES = [
  ["intake", "Intake"], ["extract", "Extract fields"], ["validate", "Validate"], ["vendor", "Verify vendor"],
  ["duplicate", "Duplicate check"], ["po", "Match PO & receipts"], ["decision", "Decision"],
];
const ICON = { pass: "✓", warn: "!", hold: "⏸", reject: "✕", error: "✕", running: "", pending: "·", APPROVE: "✓", HOLD: "⏸", REJECT: "✕" };
const WORD = { pass: "Pass", warn: "Note", hold: "Hold", reject: "Fail", error: "Error", APPROVE: "Approved", HOLD: "On hold", REJECT: "Rejected" };

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (x, cur = "USD") => x == null ? "—" : new Intl.NumberFormat("en-US", { style: "currency", currency: cur || "USD" }).format(x);
const pill = (o, text) => `<span class="pill ${esc(o)}">${ICON[o] ?? ""} ${esc(text ?? WORD[o] ?? o)}</span>`;
const when = (iso) => iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 4000);
}

/* ---------------- tabs ---------------- */
function showTab(name) {
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tabpanel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "dashboard") loadDashboard();
  if (name === "review") loadReview();
  if (name === "reference") loadReference();
}
$$(".tab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

/* ---------------- health + samples ---------------- */
async function loadHealth() {
  const h = await api("/api/health");
  $("#health").innerHTML = h.llm
    ? `<span class="dot" style="background:var(--good)"></span> LLM · <span class="mono">${esc(h.model)}</span>`
    : `<span class="dot" style="background:var(--good)"></span> Live · rule-based extraction`;
  $("#health").title = h.llm ? "An LLM reads each PDF; rules decide." : "PDF text is parsed by deterministic rules. LLM extraction (for scans and unfamiliar layouts) switches on when an API key is configured.";
  if (!h.llm) {
    $(".mode").innerHTML = `<span class="muted small">Extraction: rule-based text parser · LLM vision plugs in with an API key</span>`;
    $("#emptyNote").textContent = "A parser reads the document. Deterministic rules make the decision, so every outcome can be explained check by check.";
  }
}
async function loadSamples() {
  const list = await api("/api/samples");
  $("#samples").innerHTML = list.map((s) => `
    <div class="sample">
      <div class="t">${esc(s.title)}</div>
      <button class="btn primary" data-run="${esc(s.name)}">Run</button>
      <div class="d">${esc(s.description)}</div>
      <div class="e"><span>Expected: ${esc(s.expected)}</span><a href="/api/samples/${encodeURIComponent(s.name)}" target="_blank">View PDF ↗</a></div>
    </div>`).join("");
  $$("[data-run]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      const { run_id } = await api(`/api/samples/${encodeURIComponent(b.dataset.run)}/run${modeQuery()}`, { method: "POST" });
      openRun(run_id, true);
    } catch (e) { toast(e.message, true); }
    b.disabled = false;
  }));
}
const mode = () => $("input[name=mode]:checked")?.value || "";
const modeQuery = () => (mode() ? `?mode=${mode()}` : "");

/* ---------------- upload ---------------- */
const drop = $("#drop");
$("#file").addEventListener("change", (e) => e.target.files[0] && upload(e.target.files[0]));
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => e.dataTransfer.files[0] && upload(e.dataTransfer.files[0]));
async function upload(file) {
  const fd = new FormData();
  fd.append("file", file);
  if (mode()) fd.append("mode", mode());
  try {
    const { run_id } = await api("/api/runs", { method: "POST", body: fd });
    openRun(run_id, true);
  } catch (e) { toast(e.message, true); }
  $("#file").value = "";
}

/* ---------------- run view ---------------- */
let current = null; // {id, stages:{}, events:[], es, timer}

async function openRun(runId, live = false) {
  showTab("process");
  if (current?.es) current.es.close();
  if (current?.timer) clearInterval(current.timer);
  current = { id: runId, stages: {}, started: Date.now(), open: new Set() };
  $("#runEmpty").hidden = true;
  $("#runView").hidden = false;
  $("#decisionCard").innerHTML = "";
  $("#stages").innerHTML = "";
  $("#pdfFrame").src = `/api/runs/${runId}/file#view=FitH`;
  const run = await api(`/api/runs/${runId}`);
  current.run = run;
  $("#runFile").textContent = run.filename;
  $("#runMeta").innerHTML = `Run <span class="mono">${esc(run.run_id)}</span> · started ${esc(when(run.created_at))}`;
  renderStepper();

  if (run.status === "running") {
    current.timer = setInterval(() => ($("#runTimer").textContent = ((Date.now() - new Date(run.created_at)) / 1000).toFixed(1) + "s"), 100);
    const es = new EventSource(`/api/runs/${runId}/stream`);
    current.es = es;
    es.onmessage = (m) => {
      const e = JSON.parse(m.data);
      applyEvent(e, true);
      if (e.stage === "done") { es.close(); finishRun(runId); }
    };
    es.onerror = () => { es.close(); finishRun(runId); };
  } else {
    run.events.forEach((e) => applyEvent(e, false));
    finishRun(runId, run);
  }
}

async function finishRun(runId, run) {
  if (!current || current.id !== runId) return;
  clearInterval(current.timer);
  run = run || await api(`/api/runs/${runId}`);
  current.run = run;
  if (!current.stages.done) run.events.forEach((e) => applyEvent(e, false)); // stream dropped: replay the log
  $("#runTimer").textContent = run.duration_ms != null ? `Finished in ${(run.duration_ms / 1000).toFixed(1)}s` : "";
  renderDecision(run);
  refreshReviewCount();
}

function applyEvent(e, live) {
  if (e.stage === "done") { current.stages.done = e; return; }
  if (e.stage === "review") { current.stages.review = e; return; }
  if (e.stage === "error") {
    current.stages.error = e;
    $("#decisionCard").innerHTML = `<div class="decision REJECT"><div class="decision-word">Run failed</div><div class="decision-headline">${esc(e.title)}</div></div>`;
    return;
  }
  const prev = current.stages[e.stage];
  current.stages[e.stage] = { ...e, startedAt: prev?.startedAt || e.ts };
  if (live && e.status !== "running") {
    // auto-expand stages that didn't pass so the interesting part is visible
    if (["warn", "hold", "reject"].includes(e.status) || e.stage === "extract") current.open.add(e.stage);
  }
  if (!live && ["warn", "hold", "reject"].includes(e.status)) current.open.add(e.stage);
  renderStepper();
  renderStage(e.stage);
}

function renderStepper() {
  $("#stepper").innerHTML = STAGES.map(([k, name], i) => {
    const s = current.stages[k];
    const st = s ? s.status : "pending";
    const ic = st === "running" ? '<span class="spinner"></span>' : (ICON[st] ?? (i + 1));
    return `<li class="step ${st}" data-jump="${k}" title="${esc(s?.title || name)}"><span class="ic">${ic}</span>${esc(name)}</li>`;
  }).join("");
  $$("[data-jump]").forEach((el) => el.addEventListener("click", () => {
    const card = $(`#stage-${el.dataset.jump}`);
    if (card) { current.open.add(el.dataset.jump); card.classList.add("open"); card.scrollIntoView({ behavior: "smooth", block: "center" }); }
  }));
}

function renderStage(key) {
  const s = current.stages[key];
  const idx = STAGES.findIndex(([k]) => k === key);
  let card = $(`#stage-${key}`);
  if (!card) {
    card = document.createElement("div");
    card.className = "stage";
    card.id = `stage-${key}`;
    $("#stages").appendChild(card);
  }
  card.classList.toggle("open", current.open.has(key));
  const dur = s.status !== "running" && s.startedAt ? ((new Date(s.ts) - new Date(s.startedAt)) / 1000).toFixed(1) + "s" : "";
  card.innerHTML = `
    <div class="stage-head">
      <span class="stage-num">${idx + 1}</span>
      <span class="stage-name">${esc(STAGES[idx][1])}</span>
      ${s.status === "running" ? '<span class="pill running"><span class="spinner"></span> Running</span>' : pill(s.status)}
      <span class="stage-title">${esc(s.title)}</span>
      <span class="stage-time">${dur}</span>
    </div>
    <div class="stage-body">${s.status === "running" ? '<span class="muted small">Working…</span>' : stageBody(key, s.detail || {})}</div>`;
  $(".stage-head", card).addEventListener("click", () => {
    current.open.has(key) ? current.open.delete(key) : current.open.add(key);
    card.classList.toggle("open");
  });
}

function checksList(checks) {
  if (!checks?.length) return "";
  return `<ul class="checks">${checks.map((c) => `
    <li>${pill(c.outcome)}<span class="clabel">${esc(c.label)}</span><span class="cmsg">${esc(c.message)}${c.queue && ["hold"].includes(c.outcome) ? ` <span class="muted small">→ ${esc(queueName(c.queue))}</span>` : ""}</span></li>`).join("")}</ul>`;
}
const queueName = (q) => ({ fraud: "Treasury / Fraud review", vendor: "Vendor management", procurement: "Procurement", ap: "AP clerk", approver: "Budget approver" }[q] || q);

function stageBody(key, d) {
  if (key === "intake") {
    return `<div class="kv">
      <span class="k">File</span><span class="v">${esc(d.filename)}</span><span></span>
      <span class="k">Type</span><span class="v">${esc(d.kind)} PDF · ${d.pages} page(s)</span><span></span>
      <span class="k">Text layer</span><span class="v">${d.text_chars} characters${d.kind === "scanned" ? " (image only: needs vision/OCR)" : ""}</span><span></span>
      <span class="k">Size / SHA-256</span><span class="v mono">${d.size_kb} KB · ${esc(d.sha256)}…</span><span></span>
    </div>`;
  }
  if (key === "extract") return extractBody(d);
  if (key === "vendor") {
    const v = d.vendor;
    return checksList(d.checks) + (v ? `<div class="subhead">Vendor master record</div><div class="kv">
      <span class="k">Vendor</span><span class="v">${esc(v.name)} (${esc(v.vendor_id)})</span><span></span>
      <span class="k">Bank on file</span><span class="v">acct ••${esc(v.bank_account_last4)} · routing ${esc(v.routing)}</span><span></span>
      <span class="k">Terms</span><span class="v">${esc(v.payment_terms)}</span><span></span></div>` : "");
  }
  if (key === "po") return poBody(d);
  if (key === "decision") return decisionDetail(d);
  return checksList(d.checks);
}

function extractBody(d) {
  const inv = d.invoice || {};
  const conf = inv.confidence || {};
  const meta = d.meta || {};
  const cur = inv.currency || "USD";
  const field = (label, val, ck, fmt) => {
    const has = val !== null && val !== undefined && val !== "";
    const c = conf[ck];
    const confHtml = ck && has ? `<span class="conf"><span class="conf-bar ${c < 0.6 ? "low" : ""}"><i style="width:${Math.round((c || 0) * 100)}%"></i></span>${Math.round((c || 0) * 100)}%</span>` : "<span></span>";
    return `<span class="k">${label}</span><span class="v ${has ? "" : "null"}">${has ? esc(fmt ? fmt(val) : val) : "not found"}</span>${confHtml}`;
  };
  const bank = inv.bank || {};
  const lines = inv.line_items || [];
  return `
    <div class="meta-line">
      <span>${d.mode === "llm" ? pill("pass", "LLM") : pill("neutral", "Rule-based parser")}</span>
      ${meta.model ? `<span>model <span class="mono">${esc(meta.model)}</span></span><span>${meta.input_tokens} in / ${meta.output_tokens} out tokens</span>` : ""}
      ${meta.llm_error ? `<span style="color:var(--crit-ink)">LLM error: ${esc(meta.llm_error)}</span>` : ""}
    </div>
    <div class="kv">
      ${field("Vendor", inv.vendor_name, "vendor_name")}
      ${field("Invoice number", inv.invoice_number, "invoice_number")}
      ${field("Invoice date", inv.invoice_date, "invoice_date")}
      ${field("Due date", inv.due_date)}
      ${field("PO number", inv.po_number, "po_number")}
      ${field("Subtotal", inv.subtotal, null, (x) => money(x, cur))}
      ${field("Tax", inv.tax_amount, null, (x) => money(x, cur))}
      ${field("Shipping", inv.shipping_amount, null, (x) => money(x, cur))}
      ${field("Total", inv.total, "total", (x) => money(x, cur))}
      ${field("Remit-to bank", [bank.bank_name, bank.account_number && "acct " + bank.account_number, bank.routing_number && "routing " + bank.routing_number].filter(Boolean).join(" · ") || null)}
      ${field("Remit email", inv.remit_email)}
      ${field("Payment notes", inv.notes)}
    </div>
    <div class="subhead">Line items (${lines.length})</div>
    ${lines.length ? `<table class="table compact"><thead><tr><th>SKU</th><th>Description</th><th class="num">Qty</th><th class="num">Unit</th><th class="num">Amount</th></tr></thead><tbody>
      ${lines.map((l) => `<tr><td class="mono">${esc(l.sku || "—")}</td><td>${esc(l.description)}</td><td class="num">${l.quantity ?? "—"}</td><td class="num">${money(l.unit_price, cur)}</td><td class="num">${money(l.amount, cur)}</td></tr>`).join("")}
    </tbody></table>` : '<span class="muted small">No line items found.</span>'}
    ${(inv.extraction_warnings || []).length ? `<div class="subhead">Extraction notes</div><ul class="warnings">${inv.extraction_warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}`;
}

function poBody(d) {
  let html = checksList(d.checks);
  if (d.candidates?.length) {
    html += `<div class="subhead">PO inference candidates</div><table class="table compact"><thead><tr><th>PO</th><th class="num">Score</th><th class="num">Lines matched</th></tr></thead><tbody>
      ${d.candidates.map((c) => `<tr><td class="mono">${esc(c.po_number)}</td><td class="num">${Math.round(c.score * 100)}%</td><td class="num">${c.lines_matched}</td></tr>`).join("")}</tbody></table>`;
  }
  if (d.lines?.length) {
    const st = { ok: pill("pass", "Match"), price: pill("hold", "Price"), "over-billed": pill("hold", "Over-billed"), "not received": pill("hold", "Not received"), unmatched: pill("hold", "Not on PO") };
    html += `<div class="subhead">Line-by-line match against ${esc(d.po_number)}</div>
    <div class="table-wrap"><table class="table compact"><thead><tr><th>Invoice line</th><th>PO line</th><th class="num">Billed qty</th><th class="num">Billed before</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Price vs PO</th><th></th></tr></thead><tbody>
    ${d.lines.map((l) => `<tr>
      <td>${esc(l.description)}</td>
      <td class="mono">${esc(l.po_sku || "—")}${l.matched_by === "description" ? ` <span class="muted small">(by description, ${Math.round(l.score * 100)}%)</span>` : ""}</td>
      <td class="num">${l.qty ?? "—"}</td><td class="num">${l.billed_before ?? "—"}</td><td class="num">${l.po_qty ?? "—"}</td><td class="num">${l.received ?? "—"}</td>
      <td class="num">${l.po_price != null ? `${money(l.unit_price)} vs ${money(l.po_price)}${l.variance_pct ? ` (${l.variance_pct > 0 ? "+" : ""}${l.variance_pct}%)` : ""}` : "—"}</td>
      <td>${st[l.status] || ""}</td></tr>`).join("")}
    </tbody></table></div>`;
  }
  const b = d.balance;
  if (b) {
    const cap = Math.max(b.po_total, b.previously_invoiced + b.this_invoice);
    const prevW = Math.min(b.previously_invoiced, b.po_total) / cap * 100;
    const thisIn = Math.max(0, Math.min(b.this_invoice, b.po_total - b.previously_invoiced));
    const over = Math.max(0, b.previously_invoiced + b.this_invoice - b.po_total);
    html += `<div class="balance"><div class="subhead">PO balance</div>
      <div class="bal-bar" role="img" aria-label="PO balance">
        ${prevW ? `<div class="prev" style="width:${prevW}%" title="Previously invoiced ${money(b.previously_invoiced)}"></div>` : ""}
        ${thisIn ? `<div class="this" style="width:${thisIn / cap * 100}%" title="This invoice ${money(b.this_invoice)}"></div>` : ""}
        ${over ? `<div class="over" style="width:${over / cap * 100}%" title="Over PO by ${money(over)}"></div>` : ""}
      </div>
      <div class="bal-legend">
        <span><i class="sw" style="background:#8ba3c2"></i>Previously invoiced <b>${money(b.previously_invoiced)}</b>${b.prior_invoices?.length ? ` (${esc(b.prior_invoices.join(", "))})` : ""}</span>
        <span><i class="sw" style="background:var(--brand)"></i>This invoice <b>${money(b.this_invoice)}</b></span>
        ${over ? `<span><i class="sw" style="background:var(--crit)"></i>Over PO <b>${money(over)}</b></span>` : `<span>Remaining after <b>${money(b.remaining_after)}</b></span>`}
        <span>PO value <b>${money(b.po_total)}</b></span>
      </div></div>`;
  }
  return html;
}

function decisionDetail(d) {
  return `<div class="kv">
    <span class="k">Decision</span><span class="v">${pill(d.decision)}</span><span></span>
    ${d.queue ? `<span class="k">Routed to</span><span class="v">${esc(d.queue)}</span><span></span>` : ""}
    ${d.payment_date ? `<span class="k">Payment date</span><span class="v">${esc(d.payment_date)}</span><span></span>` : ""}
  </div>`;
}

function renderDecision(run) {
  const r = run.result?.decision;
  if (!r) return;
  const rev = run.review;
  const cur = run.currency || "USD";
  $("#decisionCard").innerHTML = `
    <div class="decision ${r.decision}">
      <div class="decision-top">
        <span class="decision-word">${ICON[r.decision]} ${WORD[r.decision].toUpperCase()}</span>
        ${r.queue ? `<span class="pill neutral">→ ${esc(r.queue)}</span>` : ""}
        <span class="muted">${esc(run.vendor || "")} · ${esc(run.invoice_number || "no invoice #")} · <b>${money(run.total, cur)}</b></span>
      </div>
      <div class="decision-headline">${esc(r.headline)}</div>
      <div class="decision-cols">
        <div><div class="label">Why</div><ul>${r.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          ${r.notes.length ? `<div class="label" style="margin-top:8px">Notes</div><ul>${r.notes.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}</div>
        <div><div class="label">Next actions</div><ul>${r.next_actions.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div>
      ${r.vendor_email ? `<div class="draft"><button class="btn ghost copy" data-copy="email">Copy</button><div class="label">Draft email to vendor (not sent; needs a human)</div>To: ${esc(r.vendor_email.to)}
Subject: ${esc(r.vendor_email.subject)}

${esc(r.vendor_email.body)}</div>` : ""}
      ${r.internal_note ? `<div class="draft"><button class="btn ghost copy" data-copy="note">Copy</button><div class="label">Internal note for ${esc(r.queue)}</div>${esc(r.internal_note)}</div>` : ""}
      ${rev ? `<div class="reviewed">${pill(rev.action === "approve" ? "APPROVE" : "REJECT", rev.action === "approve" ? "Approved on review" : "Rejected on review")} by <b>${esc(rev.reviewer)}</b> · ${esc(when(rev.at))} · "${esc(rev.note)}"</div>`
        : r.decision === "HOLD" ? `<div style="margin-top:10px"><button class="btn" id="goReview">Open in review queue →</button></div>` : ""}
    </div>`;
  $$("[data-copy]").forEach((b) => b.addEventListener("click", () => {
    const text = b.dataset.copy === "email" ? `To: ${r.vendor_email.to}\nSubject: ${r.vendor_email.subject}\n\n${r.vendor_email.body}` : r.internal_note;
    navigator.clipboard.writeText(text).then(() => toast("Copied"));
  }));
  $("#goReview")?.addEventListener("click", () => showTab("review"));
}

$("#togglePdf").addEventListener("click", () => {
  const pane = $("#pdfPane");
  pane.hidden = !pane.hidden;
  $(".run-body").classList.toggle("with-pdf", !pane.hidden);
  $("#togglePdf").textContent = pane.hidden ? "Show PDF" : "Hide PDF";
});

/* ---------------- dashboard ---------------- */
let runsCache = [];
let decisionFilter = "";
async function loadDashboard() {
  const [s, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]);
  runsCache = runs;
  const tiles = [
    ["Invoices processed", s.completed, s.failed ? `${s.failed} failed run(s)` : "all runs completed"],
    ["Touchless rate", s.touchless_rate + "%", "approved with no human touch"],
    ["Value approved", money(s.value_approved), `${s.approved} invoice(s)`],
    ["Value stopped", money(s.value_blocked), `${s.held} held · ${s.rejected} rejected`],
    ["Open holds", s.open_holds, "waiting in review queue"],
    ["Avg run time", s.avg_seconds + "s", "PDF to decision"],
  ];
  $("#kpis").innerHTML = tiles.map(([k, v, sub]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");

  const parts = [["APPROVE", s.approved], ["HOLD", s.held], ["REJECT", s.rejected]];
  const tot = s.approved + s.held + s.rejected;
  $("#mixCaption").textContent = tot ? `${tot} decided invoice(s)` : "";
  $("#mix").innerHTML = tot ? `
    <div class="mixbar" role="img" aria-label="Decision mix">${parts.filter(([, n]) => n).map(([d, n]) =>
      `<div class="${d}" style="flex:${n}" data-tip="${WORD[d]}: ${n} (${Math.round(n / tot * 100)}%)"></div>`).join("")}</div>
    <div class="legend">${parts.map(([d, n]) => `<span>${pill(d)} <b>${n}</b> <span class="muted">(${tot ? Math.round(n / tot * 100) : 0}%)</span></span>`).join("")}</div>
    ${Object.keys(s.queues).length ? `<div class="queues"><span class="muted">Open holds by queue:</span>${Object.entries(s.queues).map(([q, n]) => `<span class="pill neutral">${esc(q)}: ${n}</span>`).join("")}</div>` : ""}`
    : '<span class="muted">No decisions yet.</span>';
  bindTips($("#mix"));
  renderRunsTable();
  refreshReviewCount(runs);
}
function renderRunsTable() {
  const q = $("#search").value.toLowerCase();
  const rows = runsCache.filter((r) => (!decisionFilter || r.decision === decisionFilter) &&
    (!q || [r.vendor, r.invoice_number, r.filename, r.headline].join(" ").toLowerCase().includes(q)));
  $("#runsEmpty").hidden = rows.length > 0;
  $("#runsTable tbody").innerHTML = rows.map((r) => {
    const dec = r.status === "running" ? pill("running", "Running") : r.status === "failed" ? pill("error", "Failed") : pill(r.decision);
    const rev = r.review ? ` <span class="muted small">→ ${r.review.action === "approve" ? "approved" : "rejected"} on review</span>` : "";
    return `<tr class="click" data-open="${esc(r.run_id)}" title="${esc(r.headline || "")}">
      <td class="small">${esc(when(r.created_at))}</td>
      <td><div>${esc(r.invoice_number || "—")}</div><div class="muted small">${esc(r.filename)}</div></td>
      <td>${esc(r.vendor || "—")}</td>
      <td class="num">${money(r.total, r.currency)}</td>
      <td>${dec}${rev}</td>
      <td class="small">${esc(r.queue || "—")}</td>
      <td class="small">${r.extraction_mode === "llm" ? "LLM" : r.extraction_mode === "rules" ? "Rule-based" : "—"}</td>
      <td class="num small">${r.duration_ms != null ? (r.duration_ms / 1000).toFixed(1) + "s" : "—"}</td></tr>`;
  }).join("");
  $$("[data-open]").forEach((tr) => tr.addEventListener("click", () => openRun(tr.dataset.open)));
}
$("#search").addEventListener("input", renderRunsTable);
$$("#decisionFilter .chip").forEach((c) => c.addEventListener("click", () => {
  decisionFilter = c.dataset.d;
  $$("#decisionFilter .chip").forEach((x) => x.classList.toggle("on", x === c));
  renderRunsTable();
}));
function bindTips(root) {
  let tip = $(".tip") || Object.assign(document.createElement("div"), { className: "tip", hidden: true });
  document.body.appendChild(tip);
  $$("[data-tip]", root).forEach((el) => {
    el.addEventListener("mousemove", (e) => { tip.hidden = false; tip.textContent = el.dataset.tip; tip.style.left = e.clientX + 12 + "px"; tip.style.top = e.clientY + 12 + "px"; });
    el.addEventListener("mouseleave", () => (tip.hidden = true));
  });
}

/* ---------------- review queue ---------------- */
async function refreshReviewCount(runs) {
  runs = runs || await api("/api/runs");
  const n = runs.filter((r) => r.decision === "HOLD" && !r.review).length;
  const el = $("#reviewCount");
  el.hidden = !n; el.textContent = n;
}
async function loadReview() {
  const runs = (await api("/api/runs")).filter((r) => r.decision === "HOLD");
  const open = runs.filter((r) => !r.review);
  const done = runs.filter((r) => r.review);
  const full = await Promise.all(open.map((r) => api(`/api/runs/${r.run_id}`)));
  $("#reviewList").innerHTML = (open.length ? "" : '<div class="muted empty-row">Nothing waiting for review.</div>') +
    full.map((r) => {
      const d = r.result.decision;
      return `<div class="review-card" data-id="${esc(r.run_id)}">
        <div class="row"><div><b>${esc(r.vendor || "Unknown vendor")}</b> · ${esc(r.invoice_number || "no #")} · ${money(r.total, r.currency)}</div>
          <div>${pill("HOLD")} <span class="pill neutral">→ ${esc(r.queue)}</span> <button class="btn ghost" data-view="${esc(r.run_id)}">View run</button></div></div>
        <ul>${d.reasons.map((x) => `<li class="small">${esc(x)}</li>`).join("")}</ul>
        <textarea placeholder="Note for the audit trail (required), e.g. 'Confirmed by phone with vendor contact on file'"></textarea>
        <div class="btns"><button class="btn danger" data-act="reject">Reject</button><button class="btn good" data-act="approve">Approve for payment</button></div>
      </div>`;
    }).join("") +
    (done.length ? `<div class="subhead" style="margin-top:20px">Reviewed</div><table class="table compact"><tbody>${done.map((r) =>
      `<tr class="click" data-open="${esc(r.run_id)}"><td>${esc(r.vendor)}</td><td>${esc(r.invoice_number || "—")}</td><td class="num">${money(r.total)}</td>
       <td>${pill(r.review.action === "approve" ? "APPROVE" : "REJECT")}</td><td class="small">${esc(r.review.reviewer)}: "${esc(r.review.note)}"</td></tr>`).join("")}</tbody></table>` : "");
  $$("#reviewList [data-view]").forEach((b) => b.addEventListener("click", () => openRun(b.dataset.view)));
  $$("#reviewList [data-open]").forEach((b) => b.addEventListener("click", () => openRun(b.dataset.open)));
  $$("#reviewList [data-act]").forEach((b) => b.addEventListener("click", async () => {
    const card = b.closest(".review-card");
    try {
      await api(`/api/runs/${card.dataset.id}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: b.dataset.act, note: $("textarea", card).value, reviewer: $("#reviewer").value || "AP reviewer" }),
      });
      toast(b.dataset.act === "approve" ? "Approved and released for payment" : "Rejected");
      loadReview(); refreshReviewCount();
    } catch (e) { toast(e.message, true); }
  }));
}

/* ---------------- reference ---------------- */
async function loadReference() {
  const d = await api("/api/reference");
  $("#poList").innerHTML = d.purchase_orders.map((p) => {
    const pct = Math.min(100, p.invoiced / p.total * 100);
    return `<div class="po">
      <div class="po-top"><span><b class="mono">${esc(p.po_number)}</b> · ${esc(d.vendors.find((v) => v.vendor_id === p.vendor_id)?.name)} <span class="muted small">· ${esc(p.requester)}</span></span>
        <span class="num">${money(p.invoiced)} / ${money(p.total)}</span></div>
      <div class="po-bar"><i class="${pct >= 99.9 ? "full" : ""}" style="width:${pct}%"></i></div>
      <div class="muted small" style="margin-top:4px">${p.lines.map((l) => `${esc(l.sku)} ${l.qty}×${money(l.unit_price)} (rcvd ${l.qty_received})`).join(" · ")}</div></div>`;
  }).join("");
  $("#vendorList").innerHTML = `<table class="table compact"><thead><tr><th>ID</th><th>Vendor</th><th>Status</th><th>Bank</th><th>Terms</th></tr></thead><tbody>
    ${d.vendors.map((v) => `<tr><td class="mono">${esc(v.vendor_id)}</td><td>${esc(v.name)}${v.block_reason ? `<div class="muted small">${esc(v.block_reason)}</div>` : ""}</td>
    <td>${v.status === "active" ? pill("pass", "Active") : pill("reject", "Blocked")}</td><td class="mono">••${esc(v.bank_last4)}</td><td>${esc(v.payment_terms)}</td></tr>`).join("")}</tbody></table>`;
  const p = d.policy;
  $("#policy").innerHTML = `<ul class="small" style="margin:0;padding-left:18px;line-height:1.8">
    <li>Unit price tolerance vs PO: <b>±${p.price_tolerance_pct}%</b></li>
    <li>Cumulative PO overrun tolerance: <b>${p.po_overrun_tolerance_pct}%</b></li>
    <li>Arithmetic rounding slack: <b>${money(p.math_tolerance)}</b></li>
    <li>Auto-approval limit: <b>${money(p.auto_approve_limit)}</b> (above → budget approver)</li>
    <li>Low extraction confidence: <b>&lt; ${Math.round(p.low_confidence_threshold * 100)}%</b> → AP clerk verifies</li>
    <li>Bank details differ from master → <b>always</b> held for Treasury call-back</li></ul>`;
  $("#ledgerTable").innerHTML = `<thead><tr><th>Invoice</th><th>Vendor</th><th>PO</th><th>Date</th><th class="num">Total</th><th>Status</th><th>Source</th></tr></thead><tbody>
    ${d.ledger.slice().reverse().map((e) => `<tr><td class="mono">${esc(e.invoice_number || "—")}</td><td>${esc(e.vendor_id || "—")}</td><td class="mono">${esc(e.po_number || "—")}</td>
    <td>${esc(e.invoice_date || "—")}</td><td class="num">${money(e.total)}</td>
    <td>${pill({ paid: "pass", approved: "pass", on_hold: "hold", rejected: "reject" }[e.status], e.status.replace("_", " "))}</td>
    <td class="small">${e.run_id ? `<a href="#" data-open="${esc(e.run_id)}">run ${esc(e.run_id)}</a>` : "pre-existing"}</td></tr>`).join("")}</tbody>`;
  $$("#ledgerTable [data-open]").forEach((a) => a.addEventListener("click", (ev) => { ev.preventDefault(); openRun(a.dataset.open); }));
}
$("#resetBtn").addEventListener("click", async () => {
  if (!confirm("Delete all runs and restore the starting data?")) return;
  await api("/api/reset", { method: "POST" });
  toast("Demo data reset");
  $("#runView").hidden = true; $("#runEmpty").hidden = false;
  loadReference(); refreshReviewCount();
});

/* ---------------- boot ---------------- */
loadHealth();
loadSamples();
refreshReviewCount();
const deep = new URLSearchParams(location.search).get("run");
if (deep) openRun(deep);
