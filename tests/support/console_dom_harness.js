// Executes the real console script (app/console/app.js) against the element ids
// of the real page (app/console/index.html) with a minimal DOM and a stubbed API.
// Usage: node console_dom_harness.js <index.html> <app.js>   -> prints JSON results.
// No browser or npm package needed; every getElementById for an id that the page
// does not contain returns null, exactly as in a browser.
"use strict";
const fs = require("fs");
const vm = require("vm");

const [htmlPath, scriptPath] = process.argv.slice(2);
const html = fs.readFileSync(htmlPath, "utf8");
const script = fs.readFileSync(scriptPath, "utf8");

// ids and their initial classes from the page
const initial = new Map();
for (const m of html.matchAll(/<[a-z0-9]+\b([^>]*)\bid="([^"]+)"([^>]*)>/gi)) {
  const attrs = m[1] + m[3];
  const cls = (attrs.match(/class="([^"]*)"/) || [, ""])[1];
  initial.set(m[2], cls.split(/\s+/).filter(Boolean));
}

class ClassList {
  constructor(el, names) { this.el = el; this.set = new Set(names); }
  add(...n) { n.forEach((x) => this.set.add(x)); }
  remove(...n) { n.forEach((x) => this.set.delete(x)); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) { const on = force === undefined ? !this.set.has(n) : force; on ? this.set.add(n) : this.set.delete(n); return on; }
}
class Node {
  constructor(tag, id) {
    this.tagName = tag; this.id = id; this.children = []; this._text = ""; this.listeners = {};
    this.classList = new ClassList(this, initial.get(id) || []); this.disabled = false; this.value = ""; this.attrs = {};
  }
  get className() { return [...this.classList.set].join(" "); }
  set className(v) { this.classList = new ClassList(this, String(v).split(/\s+/).filter(Boolean)); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  get firstChild() { return this.children[0] || null; }
  append(...nodes) { for (const n of nodes) this.children.push(typeof n === "string" ? textNode(n) : n); }
  appendChild(n) { this.append(n); return n; }
  removeChild(n) { this.children = this.children.filter((c) => c !== n); return n; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  async dispatch(type, event = {}) { for (const fn of this.listeners[type] || []) await fn({ preventDefault() {}, ...event }); }
  click() { return this.dispatch("click"); }
  focus() {}
  setAttribute(k, v) { this.attrs[k] = v; if (k === "src") this.src = v; }
  removeAttribute(k) { delete this.attrs[k]; if (k === "src") this.src = undefined; }
  find(pred) { if (pred(this)) return this; for (const c of this.children) { const f = c.find ? c.find(pred) : null; if (f) return f; } return null; }
}
const textNode = (t) => ({ textContent: String(t), find: () => null });

const elements = new Map();
const docListeners = {};
const document = {
  getElementById(id) {
    if (!initial.has(id)) return null;
    if (!elements.has(id)) elements.set(id, new Node("div", id));
    return elements.get(id);
  },
  createElement(tag) { return new Node(tag, null); },
  createTextNode: textNode,
  addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
};

// --- stubbed API -------------------------------------------------------------------
const CLAIM = { claim_id: "CLM-2024-1800", incident_type: "Parking lot collision", incident_date: "2024-02-14",
  claim_status: "Open", vehicle_year: 2021, vehicle_make: "Toyota", vehicle_model: "Camry", vehicle_acv_usd: 24500,
  repair_estimate_usd: 3200, incident_description: "Backed into in a lot", damage_description: "Rear bumper",
  injuries_reported: "No", police_report_filed: "No", prior_claims_12mo: 0, fraud_risk_score: 0.05 };
const POLICY = { policy_id: "POL-TXA-88000", coverage_type: "Full Coverage", collision_coverage: "Yes",
  comprehensive_coverage: "Yes", collision_deductible_usd: 500, comprehensive_deductible_usd: 500,
  policy_start: "2023-06-01", policy_end: "2024-05-31", policy_status: "Active" };
const DOCS = [{ document_id: "DOC-00001", document_type: "FNOL_FORM", description: "First notice", page_count: "2", ocr_status: "Completed" },
  { document_id: "DOC-00018", document_type: "REPAIR_ESTIMATE", description: "Estimate", page_count: "1", ocr_status: "Pending" }];
const RECOMMENDATION = { claim_id: "CLM-2024-1800", decision: "approve", specialist_route: null, engine: "model_assisted",
  ai_analysis_status: "validated", reason: "All checks passed.", summary: "Consistent evidence.", coverage_reasoning: "Collision covered.",
  fraud_reasoning: "", cited_clause_ids: ["CLS-COLL-001"], rule_source_clauses: [], additional_concerns: ["coverage_agent_uncertain"],
  pending_documents: [], senior_confirmation_reasons: [], confirmation: "Recommendation only - a licensed adjuster must confirm.",
  business_rules: { rule_decision: "flag_review", gate_fired: "first_pass_band_unresolved", next_step: "Confirm",
    figures: { loss_category: "collision", deductible_usd: "500.00", covered_amount_usd: "3200.00", net_payable_usd: "2700.00", total_loss_ratio: "0.1306" } },
  fraud_siu: { recommendation: "NO_SIU_INDICATORS", siu_referral_recommended: false, fraud_indicators: [], reasoning: "None.", uncertainty: false } };

const calls = [];
let releaseRecommendation;
const json = (body, status = 200) => Promise.resolve({ ok: status < 400, status, json: async () => body, blob: async () => body });
function fetch(path, options = {}) {
  calls.push(`${options.method || "GET"} ${path}`);
  if (path === "/token") return json({ access_token: "token", token_type: "bearer" });
  if (path === "/me") return json({ user_id: "alice", name: "Alice Tran", role: "Adjuster", can_view_documents: true,
    recommendations_today: 0, daily_recommendation_limit: 25 });
  if (path === "/claims") return json({ claims: [{ claim_id: "CLM-2024-1800" }], count: 1 });
  if (path === "/policy-clauses") return json({ clauses: { "CLS-COLL-001": "Collision coverage" } });
  if (path === "/claims/CLM-2024-1800") return json({ claim: CLAIM, policy: POLICY, documents: DOCS, can_view_documents: true });
  if (path === "/claims/CLM-2024-1800/recommendation") return new Promise((resolve) => { releaseRecommendation = () => resolve(json(RECOMMENDATION)); }).then((r) => r);
  if (path.endsWith("/pdf")) return json(Buffer.from("%PDF-1.4"));
  if (path === "/claims/CLM-2024-2019") return json({ detail: "Access to this claim is denied." }, 403);
  return json({ detail: "not found" }, 404);
}

const sandbox = { document, fetch, console, setInterval, clearInterval, Date, Math, Number, String, Promise, URLSearchParams,
  Blob: class { constructor(parts, opts) { this.parts = parts; this.type = opts && opts.type; } },
  URL: { createObjectURL: () => "blob:pdf-1", revokeObjectURL: () => {} }, window: { open: () => {} } };
sandbox.globalThis = sandbox;

const tick = () => new Promise((r) => setTimeout(r, 0));
const hidden = (id) => document.getElementById(id).classList.contains("hidden");
const out = { errors: [], checks: {} };
process.on("unhandledRejection", (e) => out.errors.push(String(e && e.stack || e)));

(async () => {
  try {
    vm.runInNewContext(script, sandbox, { filename: "app.js" });
    for (const fn of docListeners.DOMContentLoaded || []) fn();
    document.getElementById("username").value = "alice";
    document.getElementById("password").value = "harness-placeholder";
    await document.getElementById("login-form").dispatch("submit");
    for (let i = 0; i < 5; i++) await tick();
    out.checks.signed_in = !hidden("app-view") && hidden("login-view");
    out.checks.user_shown = document.getElementById("who-name").textContent;

    // select the claim from the list
    const item = document.getElementById("claim-list").find((n) => n.tagName === "button" && n.textContent === "CLM-2024-1800");
    try { await item.click(); } catch (e) { out.errors.push(`selectClaim: ${e.message}`); }
    for (let i = 0; i < 5; i++) await tick();
    out.checks.claim_view_visible = !hidden("claim-view");
    out.checks.empty_state_hidden = hidden("empty-state");
    out.checks.claim_title = document.getElementById("claim-title").textContent;
    out.checks.cms_status = document.getElementById("cms-status") ? document.getElementById("cms-status").textContent : null;
    out.checks.claim_details_rows = document.getElementById("claim-details").children.length / 2;
    out.checks.policy_rows = document.getElementById("policy-details").children.length / 2;
    out.checks.placeholder_visible_before = !hidden("rec-placeholder");
    out.checks.decision_hidden_before = hidden("decision-card");

    // generate: loading state while the request is pending
    const clicked = document.getElementById("recommend").click();
    await tick();
    out.checks.loading_visible = !hidden("rec-loading");
    out.checks.button_disabled = document.getElementById("recommend").disabled === true;
    out.checks.placeholder_hidden_during = hidden("rec-placeholder");
    await document.getElementById("recommend").click();          // duplicate click must not send a 2nd request
    releaseRecommendation(); await clicked; for (let i = 0; i < 5; i++) await tick();
    out.checks.recommendation_requests = calls.filter((c) => c.endsWith("/recommendation")).length;
    out.checks.loading_hidden_after = hidden("rec-loading");
    out.checks.decision_visible = !hidden("decision-card") && !hidden("rec-details");
    out.checks.decision_text = document.getElementById("decision").textContent;
    out.checks.net_payable = document.getElementById("net-payable").textContent;
    out.checks.confirmation = document.getElementById("confirmation").textContent;
    out.checks.button_enabled_after = document.getElementById("recommend").disabled === false;

    // PDF viewer
    const view = document.getElementById("documents").find((n) => n.tagName === "button" && n.textContent === "View PDF");
    await view.click(); for (let i = 0; i < 5; i++) await tick();
    out.checks.pdf_modal_visible = !hidden("pdf-modal");
    out.checks.pdf_src = document.getElementById("pdf-frame").src;
    await document.getElementById("pdf-close").click();
    out.checks.pdf_modal_closed = hidden("pdf-modal");

    // honest 403 for a claim outside the list
    document.getElementById("claim-filter").value = "CLM-2024-2019";
    await document.getElementById("claim-filter").dispatch("input");
    const tryOpen = document.getElementById("claim-list").find((n) => n.tagName === "button" && n.textContent.startsWith("Open CLM-2024-2019"));
    await tryOpen.click(); for (let i = 0; i < 5; i++) await tick();
    out.checks.forbidden_message = document.getElementById("claim-error").textContent;
  } catch (e) {
    out.errors.push(String(e && e.stack || e));
  }
  out.calls = calls;
  process.stdout.write(JSON.stringify(out));
})();
