/* Pramaan dashboard — a thin client over the public REST API. No build step, no CDN. */
"use strict";

const $ = (s) => document.querySelector(s);
const INR = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const inr = (n) => INR.format(n || 0);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const short = (h, n = 10) => (h ? h.slice(0, n) + "…" : "");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const ICON = { pass: "✓", warn: "!", fail: "✕", info: "i", skip: "–" };
const LABEL = { ALLOW: "ALLOW", STEP_UP: "STEP-UP", BLOCK: "BLOCK", USER_APPROVED: "APPROVED", USER_DECLINED: "DECLINED" };
const COLOR = { ALLOW: "var(--allow)", STEP_UP: "var(--step)", BLOCK: "var(--block)" };

const state = { config: null, scenarios: [], intent: "", mandate: null, decisions: [], selected: null, busy: false, requests: {} };

/* Auth: when the server sets PRAMAAN_API_KEYS / PRAMAAN_DEMO_TOKEN, ask once and keep it
   in this browser's localStorage. Nothing is embedded in the page. */
const CRED = { api_key_required: ["pramaan_api_key", "This Pramaan server requires an API key (one of PRAMAAN_API_KEYS)."],
               demo_token_required: ["pramaan_demo_token", "Reset and Tamper are protected. Enter the demo token (PRAMAAN_DEMO_TOKEN)."] };
const asking = {};

function headersFor(path) {
  const h = { "Content-Type": "application/json" };
  const key = localStorage.getItem("pramaan_api_key");
  if (key) h["Authorization"] = "Bearer " + key;
  const tok = localStorage.getItem("pramaan_demo_token");
  if (tok && path.startsWith("/demo/")) h["X-Demo-Token"] = tok;
  return h;
}

function askFor(kind) {
  // one dialog per credential, even if several requests hit 401 at once
  if (!asking[kind]) {
    asking[kind] = new Promise((resolve) => {
      const [storeKey, label] = CRED[kind];
      const modal = $("#cred-modal"), input = $("#cred-input");
      if (!modal || !input) { delete asking[kind]; resolve(false); return; } // fail closed, never hang
      $("#cred-label").textContent = label;
      input.value = "";
      modal.classList.add("open");
      setTimeout(() => input.focus(), 50);
      const done = (ok) => {
        const v = input.value.trim();
        modal.classList.remove("open");
        $("#cred-save").onclick = $("#cred-cancel").onclick = input.onkeydown = null;
        if (ok && v) localStorage.setItem(storeKey, v);
        delete asking[kind];
        resolve(!!(ok && v));
      };
      $("#cred-save").onclick = () => done(true);
      $("#cred-cancel").onclick = () => done(false);
      input.onkeydown = (e) => { if (e.key === "Enter") done(true); if (e.key === "Escape") done(false); };
    });
  }
  return asking[kind];
}

async function api(path, opts = {}, attempt = 0) {
  const res = await fetch(path, { ...opts, headers: headersFor(path) });
  if (res.status === 401 && attempt < 2) {
    const detail = (await res.json().catch(() => ({}))).detail;
    if (CRED[detail]) {
      localStorage.removeItem(CRED[detail][0]); // stored value (if any) was wrong
      if (await askFor(detail)) return api(path, opts, attempt + 1);
    }
    throw new Error(detail === "demo_token_required" ? "demo token required" : "API key required");
  }
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.json();
}

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.innerHTML = msg;
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), ms);
}

/* ---------------- mandate ---------------- */
async function compileMandate(intent) {
  state.mandate = await api("/mandates", { method: "POST", body: JSON.stringify({ intent }) });
  renderMandate();
  return state.mandate;
}

function renderMandate() {
  const m = state.mandate;
  if (!m) return;
  $("#mandate-status").textContent = `✓ signed · ${m.mandate_id}`;
  const days = Math.max(1, Math.round((new Date(m.expiry) - new Date(m.valid_from)) / 86400000));
  $("#mandate-view").innerHTML = `
    <div style="margin-top:8px">
      ${m.allowed_payees.map((p) => `<span class="chip mono" title="allowed payee">${esc(p)}</span>`).join("")}
      <span class="chip" title="total budget"><b>${inr(m.max_amount)}</b>&nbsp;budget</span>
      <span class="chip" title="per-payment cap">${inr(m.per_txn_cap)}/payment</span>
      ${m.allowed_item_categories.map((c) => `<span class="chip" title="item scope">${esc(c)} only</span>`).join("")}
      <span class="chip" title="validity and frequency">${days}d · ≤${m.max_txns} payments</span>
    </div>
    <div class="sig mono" title="SHA-256 of the compiled mandate, signed with Pramaan's Ed25519 key">🔏 ${short(m.mandate_hash, 14)} · sig ${short(m.signature, 18)}</div>
    ${m.assumptions.length ? `<details class="mx"><summary>${m.assumptions.length} compiler assumptions, shown before the agent spends</summary><ul class="assume">${m.assumptions.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></details>` : ""}`;
}

/* ---------------- scenarios ---------------- */
function renderScenarios() {
  $("#scenarios").innerHTML = state.scenarios
    .map((s, i) => {
      const exp = s.expected[s.expected.length - 1];
      const expTxt = s.expected.length > 1 ? s.expected.map((e) => LABEL[e][0]).join("·") : LABEL[exp];
      return `<button class="scn" data-id="${s.id}" style="border-left:3px solid ${COLOR[exp]}" title="Expected: ${expTxt}">
        <div class="t"><span class="n">${i + 1}</span> ${s.emoji} ${esc(s.title)}</div>
        <div class="b">${esc(s.blurb)}</div></button>`;
    })
    .join("");
  document.querySelectorAll(".scn").forEach((b) => b.addEventListener("click", () => runScenario(b.dataset.id, b)));
}

async function runScenario(id, btn) {
  if (state.busy) return;
  state.busy = true;
  const s = state.scenarios.find((x) => x.id === id);
  btn.classList.add("running");
  btn.blur();
  try {
    $("#intent").value = state.intent;
    await compileMandate(state.intent); // fresh, signed mandate per scenario → deterministic outcomes
    for (let i = 0; i < s.requests.length; i++) {
      if (i > 0) await sleep(s.delay_ms || 600);
      await submit({ ...s.requests[i], mandate_id: state.mandate.mandate_id });
    }
  } catch (e) {
    toast("⚠ " + esc(e.message));
  } finally {
    btn.classList.remove("running");
    state.busy = false;
  }
}

async function submit(req) {
  const d = await api("/payments/verify", { method: "POST", body: JSON.stringify(req) });
  state.requests[d.decision_id] = req;
  state.decisions.unshift(d);
  await showDecision(d, true);
  renderFeed();
  refreshSide();
  if (d.decision === "STEP_UP" && d.status === "PENDING_USER") openStepUp(d);
  return d;
}

async function sendCustom() {
  if (!state.mandate) await compileMandate($("#intent").value);
  const items = $("#c-items").value.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const idx = l.lastIndexOf(",");
    return idx > 0 ? { name: l.slice(0, idx).trim(), price: parseFloat(l.slice(idx + 1)) || 0 } : { name: l, price: 0 };
  });
  try {
    await submit({
      mandate_id: state.mandate.mandate_id, agent_id: "custom-agent", payee_vpa: $("#c-vpa").value.trim(),
      amount: parseFloat($("#c-amt").value) || 0, purpose: "Custom", line_items: items,
      agent_reasoning: $("#c-reason").value, source_context: $("#c-ctx").value,
    });
  } catch (e) { toast("⚠ " + esc(e.message)); }
}

/* ---------------- decision view ---------------- */
function layerStatus(d, layer) {
  const cs = d.checks.filter((c) => c.layer === layer && c.status !== "skip");
  if (!cs.length) return "skip";
  if (cs.some((c) => c.status === "fail")) return "fail";
  if (cs.some((c) => c.status === "warn")) return "warn";
  return "pass";
}

function gauge(score, decision) {
  const r = 70, c = Math.PI * r, f = Math.max(0.02, score / 100) * c;
  return `<svg viewBox="0 0 170 100">
    <path d="M15 90 A70 70 0 0 1 155 90" fill="none" stroke="#1f2635" stroke-width="13" stroke-linecap="round"/>
    <path class="g-arc" d="M15 90 A70 70 0 0 1 155 90" fill="none" stroke="${COLOR[decision]}" stroke-width="13" stroke-linecap="round"
      stroke-dasharray="${f} ${c}" style="filter: drop-shadow(0 0 6px ${COLOR[decision]})"/>
    <line x1="${15 + 0.35 * 140}" y1="96" x2="${15 + 0.35 * 140}" y2="84" stroke="#2a3346"/>
    <line x1="${15 + 0.8 * 140}" y1="96" x2="${15 + 0.8 * 140}" y2="84" stroke="#2a3346"/>
  </svg><div class="score"><b class="num" style="color:${COLOR[decision]}">${score}</b><span>risk / 100</span></div>`;
}

function highlight(text, spans, field) {
  const ss = spans.filter((s) => s.field === field).sort((a, b) => a.start - b.start);
  let out = "", pos = 0;
  for (const s of ss) {
    if (s.start < pos) continue;
    out += esc(text.slice(pos, s.start)) + `<mark title="${esc(s.label)}">${esc(text.slice(s.start, s.end))}</mark>`;
    pos = s.end;
  }
  return out + esc(text.slice(pos));
}

async function showDecision(d, animate = false) {
  state.selected = d.decision_id;
  if (!state.requests[d.decision_id]) {
    try { state.requests[d.decision_id] = await api(`/decisions/${d.decision_id}/request`); } catch { /* reset server */ }
  }
  const req = state.requests[d.decision_id] || {};
  $("#dec-id").textContent = `${d.decision_id} · receipt #${d.receipt_index}`;
  const l1 = layerStatus(d, "L1"), l2 = layerStatus(d, "L2");
  const judge = d.checks.find((c) => c.id === "intent_judge");
  const l3 = layerStatus(d, "L3");
  const l3sub = !d.layers.L3.judge_invoked ? "scan only · ₹0" : d.layers.L3.llm_called ? "scan + LLM" : "scan + heuristic";
  const railSt = d.rail && d.rail.status === "SUCCESS" ? "pass" : d.status === "PENDING_USER" ? "warn" : "fail";
  const railSub = d.rail && d.rail.status === "SUCCESS" ? "paid" : d.status === "PENDING_USER" ? "awaiting you" : "never reached";
  const stages = [
    ["🤖", "Agent", esc(d.agent_id), "pass"],
    ["L1", "Rules", `${d.layers.L1.ms.toFixed(2)} ms`, l1],
    ["L2", "Payee trust", `${d.layers.L2.ms.toFixed(2)} ms`, l2],
    ["L3", "Intent", l3sub, l3],
    ["₹", "UPI rail (sim)", railSub, railSt],
  ];
  const ctx = req.source_context || "";
  const reasoning = req.agent_reasoning || "";
  const hasCtxSpans = d.spans.some((s) => s.field === "source_context");
  const hasReasonSpans = d.spans.some((s) => s.field === "agent_reasoning");
  const RANKST = { fail: 0, warn: 1, info: 2 };
  const notPass = d.checks.filter((c) => !["pass", "skip"].includes(c.status))
    .sort((a, b) => RANKST[a.status] - RANKST[b.status] || b.weight - a.weight);
  const passed = d.checks.filter((c) => ["pass", "skip"].includes(c.status));
  const spanLabels = [...new Set(d.spans.flatMap((s) => s.label.split(" + ")))];
  const ctxBlock = ctx ? `<div class="section-t">What the agent read ${hasCtxSpans ? '<span class="cchip fail" style="text-transform:none;letter-spacing:0">⚠ injected text highlighted</span>' : ""}</div>
      <pre class="ctx">${highlight(ctx, d.spans, "source_context")}</pre>
      ${spanLabels.length ? `<div class="chips" style="margin-top:6px">${spanLabels.map((l) => `<span class="cchip fail">${esc(l)}</span>`).join("")}</div>` : ""}` : "";

  $("#decision").innerHTML = `
    <div class="verdict">
      <div class="gauge">${gauge(d.risk_score, d.decision)}</div>
      <div>
        <span class="badge ${d.decision}">${d.decision === "ALLOW" ? "✓" : d.decision === "BLOCK" ? "⛔" : "⚠"} ${LABEL[d.decision]}</span>
        ${d.status === "USER_APPROVED" ? '<span class="badge ALLOW" style="margin-left:6px;font-size:12px">USER APPROVED</span>' : ""}
        ${d.status === "USER_DECLINED" ? '<span class="badge BLOCK" style="margin-left:6px;font-size:12px">USER DECLINED</span>' : ""}
        <div class="headline">${esc(d.headline)}</div>
        <div class="meta"><span><b>${inr(d.amount)}</b> → <span class="mono">${esc(d.payee_vpa)}</span></span>
          <span>${esc(d.purpose || "")}</span><span>decided in <b class="num">${d.latency_ms} ms</b></span></div>
      </div>
    </div>
    <div class="pipeline">${stages.map((s, i) => `<div class="stage ${animate ? "" : s[3]}" data-st="${s[3]}" data-i="${i}">
      <div class="node">${s[0] === "🤖" || s[0] === "₹" ? s[0] : `<b style="font-size:12px">${s[0]}</b>`}</div>
      <div class="lbl">${s[1]}</div><div class="sub">${s[2]}</div></div>`).join("")}</div>

    <div class="section-t">Checks</div>
    <div class="chips">${d.checks.map((c) => `<span class="cchip ${c.status}" title="${esc(c.reason)}"><span class="ly">${c.layer}</span>${ICON[c.status]} ${esc(c.name.split(" · ")[0])}</span>`).join("")}</div>

    ${hasCtxSpans ? ctxBlock : ""}
    ${notPass.length ? `<div class="section-t">Why</div><ul class="reasons">${notPass.map(reasonLi).join("")}</ul>` : ""}
    ${judge && judge.status !== "skip" && !notPass.includes(judge) ? `<div class="section-t">Intent judge</div><ul class="reasons">${reasonLi(judge)}</ul>` : ""}
    ${!hasCtxSpans && ctx ? ctxBlock : ""}
    ${reasoning ? `<div class="section-t">Agent's reasoning</div><pre class="ctx">${highlight(reasoning, d.spans, "agent_reasoning")}</pre>` : ""}

    <div class="section-t">UPI rail (simulated)</div>
    ${railBox(d)}

    <details style="margin-top:12px"><summary class="muted" style="cursor:pointer;font-size:12px">All ${passed.length} passing checks</summary>
      <ul class="reasons" style="margin-top:6px">${passed.map(reasonLi).join("")}</ul></details>`;

  if (animate) {
    const nodes = document.querySelectorAll(".stage");
    for (const n of nodes) {
      await sleep(170);
      n.classList.add(n.dataset.st, "on");
    }
  }
  document.querySelectorAll(".feed li").forEach((li) => li.classList.toggle("sel", li.dataset.id === d.decision_id));
}

function reasonLi(c) {
  return `<li><span class="ic ${c.status}">${ICON[c.status]}</span><div>${esc(c.reason)}<div class="nm">${c.layer} · ${esc(c.name)}</div></div></li>`;
}

function railBox(d) {
  if (d.rail && d.rail.status === "SUCCESS")
    return `<div class="rail ok"><span class="big">✅</span><div><b>Payment credited</b> · UTR <span class="mono">${d.rail.utr}</span><div class="muted" style="font-size:12px">${esc(d.rail.psp)} accepted it only because receipt #${d.receipt_index} carries a valid Pramaan signature.</div></div></div>`;
  if (d.status === "PENDING_USER")
    return `<div class="rail wait"><span class="big">⏳</span><div><b>Waiting for you</b> — the agent cannot pay until you confirm with your UPI PIN.<div style="margin-top:6px"><button class="btn" onclick="openStepUpById('${d.decision_id}')">Review &amp; confirm</button></div></div></div>`;
  if (d.status === "USER_DECLINED")
    return `<div class="rail no"><span class="big">🙅</span><div><b>You declined.</b> ${inr(d.amount)} never left your account.</div></div>`;
  return `<div class="rail no"><span class="big">🛑</span><div><b>Never reached the UPI rail.</b> ${inr(d.amount)} stayed in your account.<div class="muted" style="font-size:12px">Blocked decisions get a signed receipt too — the PSP would refuse it.</div></div></div>`;
}

/* ---------------- feed / stats / receipts ---------------- */
function renderFeed() {
  if (!state.decisions.length) {
    $("#feed").innerHTML = '<li class="dim" style="cursor:default">No agent payments yet.</li>';
    return;
  }
  $("#feed").innerHTML = state.decisions
    .map((d) => {
      const st = d.status === "USER_APPROVED" ? "USER_APPROVED" : d.status === "USER_DECLINED" ? "USER_DECLINED" : d.decision;
      const col = { USER_APPROVED: "var(--allow)", USER_DECLINED: "var(--block)" }[st] || COLOR[d.decision];
      return `<li data-id="${d.decision_id}" class="${d.decision_id === state.selected ? "sel" : ""}">
        <span class="bar ${d.decision}"></span>
        <div><div class="t1 mono" style="font-size:12.5px">${esc(d.payee_vpa)}</div><div class="t2">${esc(d.headline)}</div></div>
        <div><div class="amt num">${inr(d.amount)}</div><div class="st" style="color:${col}">${LABEL[st]}</div></div></li>`;
    })
    .join("");
  document.querySelectorAll(".feed li[data-id]").forEach((li) =>
    li.addEventListener("click", () => showDecision(state.decisions.find((d) => d.decision_id === li.dataset.id))));
}

let shownProtected = 0;
function countUp(el, to, fmt) {
  const from = shownProtected, t0 = performance.now(), dur = 700;
  const step = (t) => {
    const k = Math.min(1, (t - t0) / dur), v = from + (to - from) * (1 - Math.pow(1 - k, 3));
    el.textContent = fmt(v);
    if (k < 1) requestAnimationFrame(step); else shownProtected = to;
  };
  requestAnimationFrame(step);
}

async function refreshStats() {
  const s = await api("/stats");
  countUp($("#s-protected"), s.protected_inr, inr);
  $("#s-paid").textContent = `${inr(s.paid_inr)} paid through safely`;
  $("#s-total").textContent = s.decisions;
  $("#s-allow").textContent = s.allow;
  $("#s-step").textContent = s.step_up;
  $("#s-block").textContent = s.block;
  $("#s-rules").textContent = `${Math.round(s.rules_only_pct)}%`;
  $("#s-llm").textContent = `${s.judge_invocations} judge · ${s.llm_calls} LLM call${s.llm_calls === 1 ? "" : "s"}`;
  $("#s-lat").textContent = `${s.avg_latency_ms.toFixed(2)} ms`;
}

async function refreshReceipts(verify = null) {
  const rs = await api("/receipts");
  if (!rs.length) {
    $("#chain").innerHTML = '<li class="dim" style="border-style:dashed">Genesis · 000000…</li>';
    return;
  }
  const bad = verify && !verify.valid ? verify.first_broken_index : null;
  $("#chain").innerHTML = rs
    .slice()
    .reverse()
    .map((r) => {
      const b = r.body;
      const cls = verify ? (bad === null ? "ok" : r.index === bad ? "bad" : r.index > bad ? "after-bad" : "ok") : "";
      return `<li class="${cls}">
        <div class="r1"><span><b>#${r.index}</b> <span class="tag ${b.decision}">${LABEL[b.decision] || b.decision}</span>
          <span class="muted"> ${inr(b.amount)} → ${esc(b.payee_vpa)}</span></span>
          <span>${verify ? (cls === "bad" ? "✕" : cls === "after-bad" ? "⚠" : "✓") : ""}</span></div>
        ${b.note ? `<div style="color:#fda4af;font-size:11.5px;margin-top:3px">✎ ${esc(b.note)}</div>` : ""}
        <div class="r2">hash ${short(r.hash, 16)} · prev ${short(r.prev_hash, 10)}<br/>sig ${short(r.signature, 22)} · mandate ${short(r.mandate_hash, 8)}</div></li>`;
    })
    .join("");
}

async function refreshSide() {
  await Promise.all([refreshStats(), refreshReceipts()]);
  $("#verify-box").className = "verify-box";
}

async function verifyChain() {
  const v = await api("/receipts/verify");
  await refreshReceipts(v);
  const box = $("#verify-box");
  if (v.valid) {
    box.className = "verify-box ok";
    box.innerHTML = `✓ Chain intact — ${v.length} receipts, every hash link and Ed25519 signature verifies.<br/><span class="mono" style="font-size:10.5px">head ${short(v.head, 24)} · ${v.key_id}</span>`;
  } else {
    box.className = "verify-box bad";
    const p = v.problems.find((x) => x.index === v.first_broken_index);
    box.innerHTML = `✕ Tampering detected at receipt #${v.first_broken_index}: ${esc(p.error)}. ${v.problems.length} problem(s) total.
      <div style="margin-top:6px"><button class="btn" id="btn-restore" style="padding:3px 9px;font-size:12px">Restore original</button></div>`;
    const badLi = document.querySelector(".chain li.bad");
    if (badLi) setTimeout(() => badLi.scrollIntoView({ behavior: "smooth", block: "center" }), 250);
    $("#btn-restore").onclick = async () => { await api("/demo/restore", { method: "POST" }); await verifyChain(); toast("Original receipt restored"); };
  }
}

/* ---------------- step-up modal ---------------- */
let pin = "", pending = null;
function openStepUpById(id) { openStepUp(state.decisions.find((d) => d.decision_id === id)); }
window.openStepUpById = openStepUpById;

function openStepUp(d) {
  if (document.activeElement) document.activeElement.blur();
  pending = d; pin = "";
  $("#m-amt").textContent = inr(d.amount);
  $("#m-to").innerHTML = `to <span class="mono">${esc(d.payee_vpa)}</span> · requested by <b>${esc(d.agent_id)}</b>`;
  $("#m-reasons").innerHTML = (d.step_up?.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");
  renderPin();
  $("#modal").classList.add("open");
}
function renderPin() {
  document.querySelectorAll("#pin-dots span").forEach((s, i) => s.classList.toggle("f", i < pin.length));
  $("#m-approve").disabled = pin.length < 4;
}
async function resolveStepUp(approve) {
  const d = pending;
  if (!d) return;
  $("#modal").classList.remove("open");
  try {
    const out = await api(`/payments/${d.decision_id}/confirm`, { method: "POST", body: JSON.stringify({ approve, pin: approve ? pin : null }) });
    const i = state.decisions.findIndex((x) => x.decision_id === d.decision_id);
    state.decisions[i] = out;
    await showDecision(out);
    renderFeed();
    refreshSide();
    toast(approve ? `✅ Paid ${inr(out.amount)} · UTR ${out.rail.utr} (simulated)` : `🛡️ Declined — ${inr(out.amount)} protected`);
  } catch (e) { toast("⚠ " + esc(e.message)); }
  pending = null;
}

/* ---------------- boot ---------------- */
async function boot() {
  const [config, sc, decisions] = await Promise.all([api("/config"), api("/demo/scenarios"), api("/decisions?limit=100")]);
  state.config = config;
  state.scenarios = sc.scenarios;
  state.intent = sc.intent;
  state.decisions = decisions;
  $("#intent").value = sc.intent;
  $("#pill-llm").innerHTML = config.llm_enabled
    ? `<span class="dot"></span>Intent judge: ${esc(config.llm_model)} (ambiguous cases only)`
    : `<span class="dot" style="background:#60a5fa;box-shadow:0 0 8px #60a5fa"></span>Intent judge: offline heuristic`;
  $("#pill-key").textContent = `🔑 ${config.signing_key_id}`;
  renderScenarios();
  renderFeed();
  const linked = decisions.find((d) => "#" + d.decision_id === location.hash); // deep-link: /#dec_xxx
  if (decisions.length) showDecision(linked || decisions[0]);
  await compileMandate(sc.intent);
  await refreshSide();

  $("#btn-compile").onclick = async () => { await compileMandate($("#intent").value); toast("Mandate compiled & signed"); };
  $("#btn-custom").onclick = sendCustom;
  $("#btn-verify").onclick = verifyChain;
  $("#btn-tamper").onclick = async () => {
    try {
      const t = await api("/demo/tamper", { method: "POST" });
      await refreshReceipts();
      $("#verify-box").className = "verify-box";
      toast(`✎ Insider silently rewrote receipt #${t.index} to ALLOW. Now hit “Verify chain”.`, 3500);
    } catch (e) { toast(/409/.test(e.message) ? "Run a scenario first — nothing to tamper with yet." : "⚠ " + esc(e.message)); }
  };
  $("#btn-reset").onclick = async () => {
    try { await api("/demo/reset", { method: "POST" }); } catch (e) { toast("⚠ " + esc(e.message)); return; }
    state.decisions = []; state.requests = {}; state.selected = null; shownProtected = 0;
    renderFeed();
    $("#decision").innerHTML = '<div class="empty"><div class="big">🛡️</div>Demo reset. Pick a scenario.</div>';
    $("#dec-id").textContent = "";
    await compileMandate(state.intent);
    $("#intent").value = state.intent;
    await refreshSide();
  };
  $("#pinpad").innerHTML = [1, 2, 3, 4, 5, 6, 7, 8, 9, "⌫", 0, "✓"].map((k) => `<button data-k="${k}">${k}</button>`).join("");
  $("#pinpad").addEventListener("click", (e) => {
    const k = e.target.dataset.k;
    if (k === undefined) return;
    if (k === "⌫") pin = pin.slice(0, -1);
    else if (k === "✓") { if (pin.length >= 4) resolveStepUp(true); return; }
    else if (pin.length < 4) pin += k;
    renderPin();
  });
  document.addEventListener("keydown", (e) => {
    if (!$("#modal").classList.contains("open")) return;
    e.preventDefault(); // never let keys reach buttons behind the modal
    e.stopPropagation();
    if (/^\d$/.test(e.key) && pin.length < 4) { pin += e.key; renderPin(); }
    else if (e.key === "Backspace") { pin = pin.slice(0, -1); renderPin(); }
    else if (e.key === "Enter" && pin.length >= 4) resolveStepUp(true);
    else if (e.key === "Escape") resolveStepUp(false);
  });
  $("#m-approve").onclick = () => resolveStepUp(true);
  $("#m-decline").onclick = () => resolveStepUp(false);
}

boot().catch((e) => toast("⚠ Could not reach Pramaan API: " + esc(e.message), 6000));
