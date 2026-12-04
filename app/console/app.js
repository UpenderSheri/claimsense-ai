// ClaimSense AI console (Step 5.9). Plain JavaScript, no dependencies.
// - The access token lives only in memory: closing or reloading the page signs out.
// - All server text is rendered with textContent, never parsed as HTML.
// - The UI holds no business logic: decisions, figures and permissions come from the API.
"use strict";

const state = { token: null, me: null, claims: [], claimId: null, clauses: {}, pdfUrl: null, timer: null };
const $ = (id) => document.getElementById(id);

const DECISIONS = {
  approve: "Approve",
  deny: "Deny",
  flag_review: "Flag for review",
  route_specialist: "Route to specialist",
};
const ROUTES = { SIU: "Special Investigations Unit (SIU)", TOTAL_LOSS_APPRAISER: "Total-loss appraiser" };

// ---------------------------------------------------------------- API helper
class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail; }
}

async function api(path, { method = "GET", body, raw = false } = {}) {
  const headers = {};
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (body instanceof URLSearchParams) headers["Content-Type"] = "application/x-www-form-urlencoded";
  let response;
  try {
    response = await fetch(path, { method, headers, body, cache: "no-store" });
  } catch {
    throw new ApiError(0, "The server could not be reached. Check your connection and try again.");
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
    502: "Claim data is temporarily unavailable (MCP service). Please try again.",
  };
  return messages[error.status] || (error.detail ? `Error: ${error.detail}` : "Something went wrong. Please try again.");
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
function humanize(code) { return String(code).replace(/_/g, " ").replace(/:/g, " · "); }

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
  closePdf();
  stopTimer();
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
  updateQuota(me.recommendations_today, me.daily_recommendation_limit);
  show($("login-view"), false); show($("session"), true); show($("app-view"), true);
  renderClaimList();
}

function updateQuota(used, limit) {
  $("quota-line").textContent = `Recommendations today: ${used} of ${limit}.`;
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

async function selectClaim(claimId) {
  state.claimId = claimId;
  renderClaimList();
  setError($("claim-error"), "");
  setError($("rec-error"), "");
  show($("rec-view"), false);
  show($("empty-state"), false);
  show($("claim-view"), false);
  $("claim-title").textContent = claimId;
  try {
    const data = await api(`/claims/${encodeURIComponent(claimId)}`);
    if (state.claimId !== claimId) return;          // another claim was selected meanwhile
    renderClaim(data);
    show($("claim-view"), true);
  } catch (error) {
    const message = explain(error);
    if (message) setError($("claim-error"), message);
  }
}

function renderClaim({ claim, policy, documents, can_view_documents: canView }) {
  $("claim-title").textContent = claim.claim_id;
  $("claim-subtitle").textContent =
    `${text(claim.incident_type)} · ${text(claim.incident_date)} · status ${text(claim.claim_status)}`;
  fillKv($("claim-details"), [
    ["Vehicle", [claim.vehicle_year, claim.vehicle_make, claim.vehicle_model].filter(Boolean).join(" ")],
    ["Actual cash value", money(claim.vehicle_acv_usd)],
    ["Repair estimate", money(claim.repair_estimate_usd)],
    ["Incident", claim.incident_description],
    ["Damage", claim.damage_description],
    ["Injuries reported", claim.injuries_reported],
    ["Police report", claim.police_report_filed],
    ["Prior claims (12 mo)", claim.prior_claims_12mo],
    ["Fraud risk score", claim.fraud_risk_score],
  ]);
  fillKv($("policy-details"), [
    ["Policy", policy.policy_id],
    ["Coverage type", policy.coverage_type],
    ["Collision", policy.collision_coverage],
    ["Comprehensive", policy.comprehensive_coverage],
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
    const cells = [doc.document_id, humanize(doc.document_type || ""), doc.description, doc.page_count];
    for (const value of cells) {
      const td = document.createElement("td"); td.textContent = text(value); row.append(td);
    }
    const ocr = document.createElement("td");
    const pill = document.createElement("span");
    const completed = doc.ocr_status === "Completed";
    pill.className = `pill ${completed ? "pill-ok" : "pill-wait"}`;
    pill.textContent = text(doc.ocr_status);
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
    $("pdf-title").textContent = `${documentId} · ${humanize(documentType || "")} · ${claimId}`;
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
  const claimId = state.claimId;
  const button = $("recommend");
  button.disabled = true;
  setError($("rec-error"), "");
  show($("rec-view"), false);
  show($("rec-loading"), true);
  const started = Date.now();
  $("rec-elapsed").textContent = "0";
  stopTimer();
  state.timer = setInterval(() => { $("rec-elapsed").textContent = String(Math.round((Date.now() - started) / 1000)); }, 1000);
  try {
    const result = await api(`/claims/${encodeURIComponent(claimId)}/recommendation`, { method: "POST" });
    if (state.claimId === claimId) { renderRecommendation(result); show($("rec-view"), true); }
  } catch (error) {
    const message = explain(error);
    if (message && state.claimId === claimId) setError($("rec-error"), message);
  } finally {
    stopTimer();
    show($("rec-loading"), false);
    button.disabled = false;
    if (state.token) {
      api("/me").then((me) => updateQuota(me.recommendations_today, me.daily_recommendation_limit)).catch(() => {});
    }
  }
}

function renderRecommendation(r) {
  const card = $("decision-card");
  card.className = `card decision-card ${r.decision || ""}`;
  let label = DECISIONS[r.decision] || text(r.decision);
  if (r.decision === "route_specialist" && r.specialist_route) label += ` — ${ROUTES[r.specialist_route] || r.specialist_route}`;
  $("decision").textContent = label;
  $("decision-meta").textContent =
    `Source: ${humanize(r.decision_source || "")} · engine ${text(r.engine)} · AI analysis ${humanize(r.ai_analysis_status || "")}`;

  const rules = r.business_rules_with_exception || r.business_rules || {};
  const figures = rules.figures || {};
  $("net-payable").textContent = money(figures.net_payable_usd);
  $("net-note").textContent = r.business_rules_with_exception
    ? "Under the documented renewal exception; conditional on adjuster confirmation."
    : r.decision === "approve" ? "Payable only after adjuster confirmation." : "Shown for reference; not an authorization.";
  $("confirmation").textContent = r.confirmation || "A licensed adjuster must confirm before any action.";
  const senior = (r.senior_confirmation_reasons || []).length > 0;
  $("senior").textContent = senior ? "Senior-adjuster confirmation required." : "";
  show($("senior"), senior);

  fillKv($("figures"), [
    ["Loss category", figures.loss_category],
    ["Deductible", money(figures.deductible_usd)],
    ["Covered amount", money(figures.covered_amount_usd)],
    ["Net payable", money(figures.net_payable_usd)],
    ["Total-loss ratio", figures.total_loss_ratio],
    ["Rule outcome", humanize(rules.rule_decision || "")],
    ["Rule gate", humanize(rules.gate_fired || "")],
    ["Next step", rules.next_step || r.next_step],
  ]);

  const fraud = r.fraud_siu;
  fillKv($("fraud"), fraud ? [
    ["Assessment", humanize(fraud.recommendation || "")],
    ["SIU referral recommended", fraud.siu_referral_recommended ? "Yes" : "No"],
    ["Indicators", (fraud.fraud_indicators || []).length ? fraud.fraud_indicators.join("; ") : "None reported"],
    ["Uncertain", fraud.uncertainty ? "Yes" : "No"],
  ] : [["Assessment", "Not run for this claim (decided by the business rules)."]]);
  $("fraud-reasoning").textContent = fraud && fraud.text_withheld
    ? "The agent's text was withheld because the analysis did not pass validation."
    : (fraud && fraud.reasoning) || r.fraud_reasoning || "";

  $("reason").textContent = text(r.reason);
  $("summary").textContent = r.summary || "";
  $("coverage-reasoning").textContent = r.coverage_reasoning || "";
  show($("summary-label"), Boolean(r.summary));
  show($("coverage-label"), Boolean(r.coverage_reasoning));
  const aiNote = r.ai_analysis_status && r.ai_analysis_status !== "validated";
  $("ai-note").textContent = aiNote
    ? `AI analysis status: ${humanize(r.ai_analysis_status)}. The recommendation comes from the deterministic business rules; agent text is shown only when the analysis validates.`
    : "";
  show($("ai-note"), aiNote);

  const citations = $("citations");
  clear(citations);
  const cited = (r.cited_clause_ids || []).map((id) => [id, "cited by the coverage analysis"]);
  const ruleSources = (r.rule_source_clauses || []).filter((id) => !(r.cited_clause_ids || []).includes(id))
    .map((id) => [id, "applied by the business rules"]);
  for (const [id, how] of [...cited, ...ruleSources]) {
    const li = document.createElement("li");
    const code = document.createElement("code"); code.textContent = id;
    li.append(code, document.createTextNode(` ${state.clauses[id] ? state.clauses[id] : ""} — ${how}`));
    citations.append(li);
  }
  if (!citations.firstChild) {
    const li = document.createElement("li"); li.className = "muted"; li.textContent = "No clause cited."; citations.append(li);
  }

  const concerns = $("concerns");
  clear(concerns);
  const items = [
    ...(r.pending_documents || []).map((d) => `Pending document ${d.document_id} (${humanize(d.document_type || "")}): ${d.why}`),
    ...(r.additional_concerns || []).map(humanize),
  ];
  for (const item of items) { const li = document.createElement("li"); li.textContent = item; concerns.append(li); }
  if (!items.length) { const li = document.createElement("li"); li.className = "muted"; li.textContent = "None."; concerns.append(li); }
}

// ---------------------------------------------------------------- Wiring
document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", signIn);
  $("logout").addEventListener("click", () => signOut("You have signed out."));
  $("claim-filter").addEventListener("input", renderClaimList);
  $("recommend").addEventListener("click", recommend);
  $("pdf-close").addEventListener("click", closePdf);
  $("pdf-open").addEventListener("click", () => { if (state.pdfUrl) window.open(state.pdfUrl, "_blank", "noopener"); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closePdf(); });
  $("username").focus();
});
