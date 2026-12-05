// AI Claim Advisor console (Step 5.9; internal project name ClaimSense). Plain JavaScript, no dependencies.
// - The access token lives only in memory: closing or reloading the page signs out.
// - All server text is rendered with textContent, never parsed as HTML.
// - The UI holds no business logic: decisions, figures and permissions come from the API.
"use strict";

const state = { token: null, me: null, claims: [], claimId: null, claimSeq: 0, clauses: {}, pdfUrl: null, timer: null, busy: false };
const CLAIM_TIMEOUT_MS = 30000;                       // a claim read normally takes a few seconds
const $ = (id) => document.getElementById(id);

const DECISIONS = {
  approve: "Approve",
  deny: "Deny",
  flag_review: "Refer for adjuster review",
  route_specialist: "Route to specialist",
};
const ROUTES = { SIU: "Special Investigations Unit (SIU)", TOTAL_LOSS_APPRAISER: "Total-loss appraiser" };
const AI_STATUS = {
  validated: "AI analysis completed and passed all safety checks",
  invalid_output: "AI output rejected by the safety checks",
  incomplete: "AI analysis stopped early",
  not_run: "AI analysis not needed (business rules decided)",
  failed: "AI analysis unavailable",
};
const GATES = {
  fraud: "Fraud screening",
  coverage: "Coverage check",
  unknown_loss_category: "Loss category unclear",
  total_loss: "Total-loss check",
  injury: "Injury check",
  documentation: "Documentation check",
  first_pass_band_unresolved: "First-pass band (approval needs validated evidence)",
  invalid_input: "Invalid claim data",
};
// Readable wording for review concerns; the original code stays visible next to it.
const CONCERNS = [
  ["incident_date_not_verified_by_documents", "Incident date is not confirmed by the documents"],
  ["documents_missing_information", "Documents are missing information"],
  ["documents_conflicting_information", "Documents contain conflicting information"],
  ["documents_exclusion_indicator", "Documents suggest a possible policy exclusion"],
  ["documents_embedded_instruction", "A document contains instructions aimed at the system (ignored)"],
  ["possible_prompt_injection", "Possible manipulation attempt in a document (ignored)"],
  ["possible_information_request", "A document asks for other records or personal data (ignored)"],
  ["coverage_agent", "Coverage analysis flagged an issue"],
  ["final_agent", "Final review flagged an issue"],
  ["fraud_agent", "Fraud analysis flagged an issue"],
  ["fraud_indicators_noted", "Fraud indicators noted"],
  ["damage_evidence", "Damage evidence is not confirmed"],
  ["incident_account", "Incident account is not confirmed"],
  ["ai_analysis_failed", "AI analysis was unavailable"],
  ["unauthorized_decision_claim", "AI text claimed a final decision and was withheld"],
  ["invalid_coverage_citations", "AI coverage citations failed validation"],
  ["renewal_evidence", "Renewal-premium evidence needs checking"],
  ["policy_exception", "Policy exception needs checking"],
  ["document_loss_date_mismatch", "A document's loss date differs from the claim"],
  ["document_injury_field_mismatch", "A document's injury field differs from the claim"],
];

// ---------------------------------------------------------------- API helper
class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail; }
}

async function api(path, { method = "GET", body, json, raw = false, timeoutMs = 0 } = {}) {
  const headers = {};
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (body instanceof URLSearchParams) headers["Content-Type"] = "application/x-www-form-urlencoded";
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  const controller = timeoutMs ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let response;
  try {
    response = await fetch(path, { method, headers, body, cache: "no-store", signal: controller ? controller.signal : undefined });
  } catch {
    if (controller && controller.signal.aborted) throw new ApiError(0, "Loading took too long. Please try again.");
    throw new ApiError(0, "The server could not be reached. Check your connection and try again.");
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!response.ok) {
    let detail = "";
    try { detail = (await response.json()).detail; } catch { /* not JSON */ }
    throw new ApiError(response.status, typeof detail === "string" ? detail : "");
  }
  return raw ? response.blob() : response.json();
}

// Honest, specific messages per status; 401 always ends the session.
function explain(error, context) {
  if (error.status === 401) {
    signOut("Your session has ended. Please sign in again.");
    return null;
  }
  const messages = {
    0: error.detail,
    403: context === "pdf" && error.detail ? error.detail
      : "Access denied: your account is not authorized for this claim. The attempt has been recorded.",
    404: error.detail || "Not found.",
    409: error.detail || "Not available yet.",
    429: error.detail || "Daily limit reached.",
    502: "Claim data is temporarily unavailable. Please try again.",
    503: error.detail || "Temporarily unavailable. Please try again later.",
  };
  return messages[error.status] || "Something went wrong while processing the request. Please try again.";
}

function show(el, visible = true) { el.classList.toggle("hidden", !visible); }
function setError(el, message) { el.textContent = message || ""; show(el, Boolean(message)); }
function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
function money(value) {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("en-US", { style: "currency", currency: "USD" }) : String(value);
}
function text(value) { return value === null || value === undefined || value === "" ? "—" : String(value); }
function humanize(code) {
  const s = String(code || "").replace(/_/g, " ").replace(/:/g, " · ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}
function friendlyConcern(code) {
  const value = String(code);
  if (value.endsWith("_uncertain")) return "The AI analysis reported uncertainty";
  const match = CONCERNS.find(([prefix]) => value.startsWith(prefix));
  return match ? match[1] : humanize(value);
}

function fillKv(el, rows) {
  clear(el);
  for (const [label, value] of rows) {
    const dt = document.createElement("dt"); dt.textContent = label;
    const dd = document.createElement("dd"); dd.textContent = text(value);
    el.append(dt, dd);
  }
}

// ---------------------------------------------------------------- Session
async function signIn(event) {
  event.preventDefault();
  const button = $("login-button");
  setError($("login-error"), "");
  button.disabled = true;
  button.textContent = "Signing in…";
  try {
    const form = new URLSearchParams({ username: $("username").value.trim(), password: $("password").value });
    const result = await api("/token", { method: "POST", body: form });
    state.token = result.access_token;
    $("password").value = "";
    await loadWorkspace();
  } catch (error) {
    state.token = null;
    setError($("login-error"), error.status === 401 ? "Incorrect username or password." : explain(error));
  } finally {
    button.disabled = false;
    button.textContent = "Sign in";
  }
}

function signOut(message) {
  state.token = null; state.me = null; state.claims = []; state.claimId = null;
  state.claimSeq += 1;                                // any claim still loading is ignored
  closePdf();
  show($("claim-loading"), false);
  show($("admin-panel"), false); show($("admin-open"), false); show($("quota-line"), false);
  stopTimer();
  state.busy = false;
  show($("app-view"), false); show($("session"), false); show($("login-view"), true);
  show($("claim-view"), false); show($("empty-state"), true);
  setError($("claim-error"), "");
  setError($("login-error"), message || "");
  $("username").focus();
}

async function loadWorkspace() {
  const [me, claims, clauses] = await Promise.all([api("/me"), api("/claims"), api("/policy-clauses")]);
  state.me = me; state.claims = claims.claims; state.clauses = clauses.clauses || {};
  $("who-name").textContent = me.name ? `${me.name} (${me.user_id})` : me.user_id;
  $("who-role").textContent = me.role || me.group;
  updateQuota(me);
  show($("admin-open"), me.is_admin === true);
  show($("login-view"), false); show($("session"), true); show($("app-view"), true);
  renderClaimList();
}

// Usage is shown to administrators only (the server omits it for everyone else).
function updateQuota(me) {
  const visible = Boolean(me && me.is_admin === true && Number.isFinite(me.daily_recommendation_limit));
  $("quota-line").textContent = visible
    ? `Recommendations used today: ${me.recommendations_today} of ${me.daily_recommendation_limit}.` : "";
  show($("quota-line"), visible);
}

// ---------------------------------------------------------------- Claims
function renderClaimList() {
  const list = $("claim-list");
  const filter = $("claim-filter").value.trim().toUpperCase();
  clear(list);
  const shown = state.claims.filter((c) => c.claim_id.toUpperCase().includes(filter));
  $("claim-count").textContent = `${state.claims.length} authorized`;
  for (const claim of shown) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = claim.claim_id;
    button.classList.toggle("active", claim.claim_id === state.claimId);
    button.addEventListener("click", () => selectClaim(claim.claim_id));
    item.append(button);
    list.append(item);
  }
  if (!shown.length) {
    const item = document.createElement("li");
    item.className = "muted small";
    item.textContent = state.claims.length ? "No claim matches the filter." : "No claims are assigned to you.";
    list.append(item);
    // A full claim number that is not in the list can still be tried: the
    // server decides, and a refusal is shown honestly (AC-5 demonstration).
    if (/^CLM-\d{4}-\d{4}$/.test(filter)) {
      const tryItem = document.createElement("li");
      const tryButton = document.createElement("button");
      tryButton.type = "button";
      tryButton.textContent = `Open ${filter} (not in your list)`;
      tryButton.addEventListener("click", () => selectClaim(filter));
      tryItem.append(tryButton);
      list.append(tryItem);
    }
  }
}

function resetRecommendationArea() {
  stopTimer();
  show($("rec-loading"), false);
  show($("decision-card"), false);
  show($("rec-details"), false);
  setError($("rec-error"), "");
  show($("rec-placeholder"), true);
  $("recommend").disabled = state.busy;
}

async function selectClaim(claimId) {
  const seq = ++state.claimSeq;                       // only the latest selection may update the page
  state.claimId = claimId;
  renderClaimList();
  setError($("claim-error"), "");
  resetRecommendationArea();
  show($("admin-panel"), false);
  show($("empty-state"), false);
  show($("claim-view"), false);
  show($("claim-loading"), true);
  $("claim-title").textContent = claimId;
  try {
    const data = await api(`/claims/${encodeURIComponent(claimId)}`, { timeoutMs: CLAIM_TIMEOUT_MS });
    if (seq !== state.claimSeq) return;               // another claim was selected meanwhile
    renderClaim(data);
    show($("claim-view"), true);
  } catch (error) {
    if (seq !== state.claimSeq) return;               // a stale failure never hides the current claim
    const message = explain(error);
    if (message) setError($("claim-error"), message);
  } finally {
    if (seq === state.claimSeq) show($("claim-loading"), false);
  }
}

function renderClaim({ claim, policy, documents, can_view_documents: canView }) {
  $("claim-title").textContent = claim.claim_id;
  $("claim-subtitle").textContent = `${text(claim.incident_type)} · incident date ${text(claim.incident_date)}`;
  $("cms-status").textContent = text(claim.claim_status);
  fillKv($("claim-details"), [
    ["Vehicle", [claim.vehicle_year, claim.vehicle_make, claim.vehicle_model].filter(Boolean).join(" ")],
    ["Actual cash value", money(claim.vehicle_acv_usd)],
    ["Repair estimate", money(claim.repair_estimate_usd)],
    ["Incident", claim.incident_description],
    ["Damage", claim.damage_description],
    ["Injuries reported", claim.injuries_reported],
    ["Police report filed", claim.police_report_filed],
    ["Prior claims (12 months)", claim.prior_claims_12mo],
    ["Fraud risk score (vendor)", claim.fraud_risk_score],
  ]);
  fillKv($("policy-details"), [
    ["Policy number", policy.policy_id],
    ["Coverage type", policy.coverage_type],
    ["Collision coverage", policy.collision_coverage],
    ["Comprehensive coverage", policy.comprehensive_coverage],
    ["Collision deductible", money(policy.collision_deductible_usd)],
    ["Comprehensive deductible", money(policy.comprehensive_deductible_usd)],
    ["Policy period", `${text(policy.policy_start)} to ${text(policy.policy_end)}`],
    ["Policy status", policy.policy_status],
  ]);

  $("documents-note").textContent = canView
    ? "Open a document to verify the recommendation against the original evidence."
    : "Document viewing is not enabled for this account.";
  const body = $("documents");
  clear(body);
  for (const doc of documents) {
    const row = document.createElement("tr");
    const cells = [doc.document_id, humanize(doc.document_type), doc.description, doc.page_count];
    for (const value of cells) {
      const td = document.createElement("td"); td.textContent = text(value); row.append(td);
    }
    const ocr = document.createElement("td");
    const pill = document.createElement("span");
    const completed = doc.ocr_status === "Completed";
    pill.className = `pill ${completed ? "pill-ok" : "pill-wait"}`;
    pill.textContent = completed ? "Completed" : `${text(doc.ocr_status)} (not readable yet)`;
    ocr.append(pill);
    const action = document.createElement("td");
    if (canView && completed) {
      const view = document.createElement("button");
      view.type = "button"; view.className = "btn-link"; view.textContent = "View PDF";
      view.addEventListener("click", () => openPdf(claim.claim_id, doc.document_id, doc.document_type));
      action.append(view);
    } else if (!completed) {
      action.className = "muted small"; action.textContent = "Not yet available";
    }
    row.append(ocr, action);
    body.append(row);
  }
}

// ---------------------------------------------------------------- PDF viewer
async function openPdf(claimId, documentId, documentType) {
  setError($("claim-error"), "");
  try {
    const blob = await api(`/claims/${encodeURIComponent(claimId)}/documents/${encodeURIComponent(documentId)}/pdf`,
      { raw: true });
    closePdf();
    state.pdfUrl = URL.createObjectURL(new Blob([blob], { type: "application/pdf" }));
    $("pdf-title").textContent = `${documentId} · ${humanize(documentType)} · ${claimId}`;
    $("pdf-frame").src = state.pdfUrl;
    show($("pdf-modal"), true);
  } catch (error) {
    const message = explain(error, "pdf");
    if (message) setError($("claim-error"), message);
  }
}

function closePdf() {
  show($("pdf-modal"), false);
  $("pdf-frame").removeAttribute("src");
  if (state.pdfUrl) { URL.revokeObjectURL(state.pdfUrl); state.pdfUrl = null; }
}

// ---------------------------------------------------------------- Recommendation
function stopTimer() { if (state.timer) { clearInterval(state.timer); state.timer = null; } }

async function recommend() {
  if (state.busy) return;                             // one request at a time
  const claimId = state.claimId;
  const button = $("recommend");
  state.busy = true;
  button.disabled = true;
  button.textContent = "Analyzing…";
  setError($("rec-error"), "");
  show($("rec-placeholder"), false);
  show($("decision-card"), false);
  show($("rec-details"), false);
  show($("rec-loading"), true);
  const started = Date.now();
  $("rec-elapsed").textContent = "0";
  stopTimer();
  state.timer = setInterval(() => { $("rec-elapsed").textContent = String(Math.round((Date.now() - started) / 1000)); }, 1000);
  try {
    const result = await api(`/claims/${encodeURIComponent(claimId)}/recommendation`, { method: "POST" });
    if (state.claimId === claimId) {
      renderRecommendation(result);
      show($("decision-card"), true);
      show($("rec-details"), true);
    }
  } catch (error) {
    const message = explain(error);
    if (message && state.claimId === claimId) {
      setError($("rec-error"), message);
      show($("rec-placeholder"), true);
    }
  } finally {
    stopTimer();
    show($("rec-loading"), false);
    state.busy = false;
    button.disabled = false;
    button.textContent = "Generate recommendation";
    if (state.token && state.me && state.me.is_admin === true) {
      api("/me").then(updateQuota).catch(() => {});
    }
  }
}

function renderRecommendation(r) {
  const card = $("decision-card");
  card.className = `card decision-card ${r.decision || ""}`;
  let label = DECISIONS[r.decision] || text(r.decision);
  if (r.decision === "route_specialist" && r.specialist_route) label += ` — ${ROUTES[r.specialist_route] || r.specialist_route}`;
  $("decision").textContent = label;
  const status = AI_STATUS[r.ai_analysis_status] || humanize(r.ai_analysis_status);
  $("decision-meta").textContent = r.engine === "model_assisted"
    ? `Based on the validated AI analysis, checked by the business rules. ${status}.`
    : `Based on the business rules. ${status}.`;

  const rules = r.business_rules_with_exception || r.business_rules || {};
  const figures = rules.figures || {};
  $("net-payable").textContent = money(figures.net_payable_usd);
  $("net-note").textContent = r.business_rules_with_exception
    ? "Under the documented renewal exception; conditional on adjuster confirmation."
    : r.decision === "approve" ? "Payable only after adjuster confirmation." : "Shown for reference; not a payment authorization.";
  $("confirmation").textContent = r.confirmation || "A licensed adjuster must confirm before any action.";
  const reasons = r.senior_confirmation_reasons || [];
  const seniorText = [
    reasons.includes("coverage_denial") ? "every denial" : null,
    reasons.includes("net_payable_above_25000") ? "net payable above $25,000" : null,
  ].filter(Boolean).join(" and ");
  $("senior").textContent = reasons.length ? `Senior-adjuster confirmation required (${seniorText || "policy rule"}).` : "";
  show($("senior"), reasons.length > 0);

  fillKv($("figures"), [
    ["Loss category", humanize(figures.loss_category)],
    ["Deductible", money(figures.deductible_usd)],
    ["Covered amount", money(figures.covered_amount_usd)],
    ["Net payable", money(figures.net_payable_usd)],
    ["Repair estimate ÷ vehicle value", figures.total_loss_ratio],
    ["Business-rule outcome", DECISIONS[rules.rule_decision] || humanize(rules.rule_decision)],
    ["Deciding rule check", GATES[rules.gate_fired] || humanize(rules.gate_fired)],
    ["Next step", rules.next_step || r.next_step],
  ]);

  const fraud = r.fraud_siu;
  fillKv($("fraud"), fraud ? [
    ["Assessment", humanize(fraud.recommendation)],
    ["SIU referral recommended", fraud.siu_referral_recommended ? "Yes" : "No"],
    ["Indicators", (fraud.fraud_indicators || []).length ? fraud.fraud_indicators.join("; ") : "None reported"],
    ["AI reported uncertainty", fraud.uncertainty ? "Yes" : "No"],
  ] : [["Assessment", "Not run for this claim (decided by the business rules)."]]);
  $("fraud-reasoning").textContent = fraud && fraud.text_withheld
    ? "The fraud analysis text was withheld because it did not pass the safety checks."
    : (fraud && fraud.reasoning) || r.fraud_reasoning || "";

  $("reason").textContent = text(r.reason);
  $("summary").textContent = r.summary || "";
  $("coverage-reasoning").textContent = r.coverage_reasoning || "";
  show($("summary-label"), Boolean(r.summary));
  show($("coverage-label"), Boolean(r.coverage_reasoning));
  const aiNote = r.ai_analysis_status && r.ai_analysis_status !== "validated";
  $("ai-note").textContent = aiNote
    ? `${status}. The recommendation comes from the business rules; AI-written text is shown only when the analysis passes all safety checks.`
    : "";
  show($("ai-note"), aiNote);

  const citations = $("citations");
  clear(citations);
  const cited = (r.cited_clause_ids || []).map((id) => [id, "cited by the AI coverage analysis"]);
  const ruleSources = (r.rule_source_clauses || []).filter((id) => !(r.cited_clause_ids || []).includes(id))
    .map((id) => [id, "applied by the business rules"]);
  for (const [id, how] of [...cited, ...ruleSources]) {
    const li = document.createElement("li");
    const code = document.createElement("code"); code.textContent = id;
    li.append(code, document.createTextNode(` ${state.clauses[id] || ""} — ${how}`));
    citations.append(li);
  }
  if (!citations.firstChild) {
    const li = document.createElement("li"); li.className = "muted"; li.textContent = "No clause cited."; citations.append(li);
  }

  const concerns = $("concerns");
  clear(concerns);
  const items = [
    ...(r.pending_documents || []).map((d) => [`Document ${d.document_id} (${humanize(d.document_type)}) is not readable yet: ${d.why}`, null]),
    ...(r.additional_concerns || []).map((code) => [friendlyConcern(code), code]),
  ];
  for (const [message, code] of items) {
    const li = document.createElement("li");
    li.textContent = message;
    if (code) { const c = document.createElement("code"); c.className = "code-hint"; c.textContent = code; li.append(" ", c); }
    concerns.append(li);
  }
  if (!items.length) { const li = document.createElement("li"); li.className = "muted"; li.textContent = "None."; concerns.append(li); }
}

// ---------------------------------------------------------------- Administration (Step 11.5)
// The page only offers these controls; the server checks the administrator role on every request.
async function openAdmin() {
  setError($("admin-error"), ""); show($("admin-ok"), false);
  show($("admin-panel"), true);
  try {
    renderAdmin(await api("/admin/quota"));
  } catch (error) {
    const message = error.status === 403 ? "Administrator access required." : explain(error);
    if (message) setError($("admin-error"), message);
  }
}

function renderAdmin(view) {
  const status = {
    ok: "saved persistently",
    stale: "saved persistently; showing the last value read because the store is briefly unreachable",
    memory: "kept in memory until restart",
    deployment: "deployment default; kept in memory until restart",
    unavailable: "THE SETTING CANNOT BE READ: new recommendations are blocked until it can",
  }[view.setting_status] || view.setting_status;
  $("admin-summary").textContent = `Current limit: ${view.daily_limit} recommendations per user per UTC day `
    + `(${status}; allowed range 0–${view.max_limit}; 0 disables new recommendations).`;
  $("admin-limit").max = String(view.max_limit);
  $("admin-limit").value = String(view.daily_limit);
  state.adminMax = view.max_limit;
  const body = $("admin-usage");
  clear(body);
  for (const u of view.usage || []) {
    const row = document.createElement("tr");
    for (const value of [u.user_id, u.name, u.role, `${u.used_today} of ${view.daily_limit}`]) {
      const td = document.createElement("td"); td.textContent = text(value); row.append(td);
    }
    body.append(row);
  }
}

async function saveAdmin(event) {
  event.preventDefault();
  setError($("admin-error"), ""); show($("admin-ok"), false);
  const raw = String($("admin-limit").value).trim();
  const max = Number.isFinite(state.adminMax) ? state.adminMax : 100;
  if (!/^\d+$/.test(raw) || Number(raw) > max) {
    setError($("admin-error"), `Enter a whole number from 0 to ${max}.`);
    return;
  }
  const button = $("admin-save");
  button.disabled = true;
  try {
    const view = await api("/admin/quota", { method: "PUT", json: { daily_limit: Number(raw) } });
    renderAdmin(view);
    $("admin-ok").textContent = `Saved. The limit is now ${view.daily_limit} per user per day.`;
    show($("admin-ok"), true);
    api("/me").then(updateQuota).catch(() => {});
  } catch (error) {
    const messages = { 403: "Administrator access required.", 422: `Enter a whole number from 0 to ${max}.`,
      503: error.detail || "The setting could not be saved. The previous value is still in force." };
    const message = messages[error.status] || explain(error);
    if (message) setError($("admin-error"), message);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- Wiring
document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", signIn);
  $("logout").addEventListener("click", () => signOut("You have signed out."));
  $("admin-open").addEventListener("click", openAdmin);
  $("admin-close").addEventListener("click", () => show($("admin-panel"), false));
  $("admin-form").addEventListener("submit", saveAdmin);
  $("claim-filter").addEventListener("input", renderClaimList);
  $("recommend").addEventListener("click", recommend);
  $("pdf-close").addEventListener("click", closePdf);
  $("pdf-open").addEventListener("click", () => { if (state.pdfUrl) window.open(state.pdfUrl, "_blank", "noopener"); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closePdf(); });
  $("username").focus();
});
