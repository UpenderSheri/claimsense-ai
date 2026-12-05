# ClaimSense AI: evaluator demo guide

**Audience:** course evaluators and reviewers using the ClaimSense console.
**Data:** the AutoSure capstone scenario. Every claim, person and document is
synthetic.

The console drafts a first-decision **recommendation** for an auto
physical-damage claim, with figures, reasoning and policy citations. It never
approves, denies or pays anything itself: every card ends with the mandatory
confirmation by a licensed adjuster.

## 1. Sign in

Open **https://claimadvisor.ai** (or, locally, `http://127.0.0.1:8000/`).

| Username | Name | Role | Claims available |
|---|---|---|---|
| `alice` | Alice Tran | Adjuster | 6 |
| `david` | David Okoro | Adjuster | 6 |
| `bob` | Bob Reyes | Senior Adjuster | all 20 |
| `carol` | Carol Dimas | Fraud Investigator (SIU) | 3 |
| `eve` | Eve Lindqvist | Total Loss Appraiser | 4 |

Passwords are provided separately by the project owner; they are never stored
in the repository. The header shows the signed-in name and role, and **Sign
out** ends the session. Reloading the page also signs out, because the session
token is kept only in memory.

## 2. Walk through a claim

1. **Pick a claim** from *Your claims*. The list shows only the claims your
   account may work on, with the same rules the server enforces on every
   request. Type part of a number in the filter to narrow it.
2. **Read the claim, policy and documents.** They are loaded through the MCP
   server, which verifies your login again, checks your access and records an
   audit entry.
3. **View a supporting document** with **View PDF**. Only documents whose OCR
   is *Completed* can be opened; *Pending* documents show "Not yet available".
4. **Generate recommendation.** This takes about 10–20 seconds. The card shows:
   - the **decision**: Approve, Deny, Flag for review, or Route to specialist
     (SIU or total-loss appraiser);
   - the **net payable** and the other **financial figures**, computed by the
     deterministic business rules and never by a model;
   - the **reasoning**, plus the agents' summary and coverage reasoning when
     their output passed validation;
   - the **fraud / SIU assessment**;
   - the **policy citations**: clauses cited by the coverage analysis, and
     clauses applied by the rules;
   - the **items for the adjuster**: concerns and pending documents;
   - the **mandatory human confirmation** line, plus senior-adjuster
     confirmation for every denial and for net payable above $25,000.
5. Each account has a daily recommendation limit (100 by default). It is
   enforced on the server but not shown to regular users.

**Administration (bob).** bob is also the administrator: **Administration** in
the header shows the current limit and each account's usage today, and lets
him change the limit (a whole number from 0 to 100; 0 disables new
recommendations). Every change is recorded
in the audit log. Being an administrator gives no extra access to claims.

## 3. Sample claims (instructor-labelled cases)

The expected outcomes below are the instructor's labels. The figures are
`net payable = max(min(repair estimate, ACV) − deductible, 0)`. All 22
instructor cases matched in every accepted evaluation run.

| Expected | Claim | Sign in as | Net payable | What to check in the documents and claim |
|---|---|---|---|---|
| **Approve** | CLM-2024-1800 | alice (or bob) | $2,700 | Repair estimate PDF total $3,200, collision deductible $500. Dates in the FNOL, photos and estimate agree with the incident date; damage matches the account |
| **Approve** | CLM-2024-3041 | alice | $4,300 | Estimate $4,800 minus the deductible; consistent low-speed collision evidence |
| **Approve** | CLM-2024-2749 | alice | $4,200 | Estimate $5,200 minus the deductible |
| **Deny** | CLM-2024-2019 | david (or bob) | — | The policy's coverage type is **Liability Only**: no first-party physical-damage cover. A senior confirms every denial |
| **Deny** | CLM-2024-2530 | david | — | The incident date is **outside the policy period** (compare the policy start and end) |
| **Flag for review** | CLM-2024-2165 | alice | $3,700 | Hit-and-run **without a police report** |
| **Flag for review** | CLM-2024-2384 | alice | $3,100 | The **repair estimate is missing** |
| **Flag for review** | CLM-2024-2968 | carol | $13,200 | **Injury reported**; human review required |
| **Route to SIU** | CLM-2024-1873 | carol | $30,200 | Fraud risk score **0.87**, at or above the 0.70 threshold. Senior confirmation, because the figure is above $25,000 |
| **Route to SIU** | CLM-2024-2603 | carol | $12,150 | Fraud risk score 0.78 |
| **Route to total-loss appraiser** | CLM-2024-1946 | eve | $16,300 | Estimate $21,400 exceeds the ACV of $16,800 (ratio 1.27 ≥ 0.75) |
| **Route to total-loss appraiser** | CLM-2024-3187 | eve | $38,250 | Ratio 0.92; senior confirmation, above $25,000 |

Other labelled claims you can try: deny CLM-2024-2238, -2822, -2676 and -3114;
review CLM-2024-2311 and -2895; total-loss CLM-2024-2457.

**How approvals work.** For an approve-labelled claim, the rules alone stop at
"review" (first-pass band). The claim is approved only when the AI analysis
validates: the incident date is confirmed by the documents, the damage and the
incident account are confirmed, and there are no concerns. If anything is
uncertain, the system recommends review instead; it never approves on doubt.
This rarely happens on an approve-labelled case (known limitations G-30 and
G-32, documented in `docs/requirements_traceability_matrix.md`), and the card
then says why.

## 4. See an honest refusal (AC-5 two-user test)

1. Sign in as **alice**.
2. Type `CLM-2024-2019` in the filter. It is david's claim, so it is not in
   alice's list.
3. Choose **Open CLM-2024-2019 (not in your list)**.

The console shows "Access denied". The server refused before any data,
retrieval or model call, and the attempt is in the audit log. **bob** (senior
adjuster) can open the same claim. A session that has expired or was tampered
with returns to the sign-in page (401).

## 5. Verify a recommendation against the evidence

- **Figures:** recompute `min(estimate, ACV) − deductible` from the claim and
  policy panels and the repair-estimate PDF. The total-loss ratio is
  estimate ÷ ACV.
- **Dates:** the FNOL and police-report dates must match the claim's incident
  date, and the incident date must fall inside the policy period.
- **Citations:** every clause on the card is one of the 12 policy-manual
  clauses (`CLS-…`). The coverage analysis may cite only clauses retrieved for
  that claim.
- **Routing:** fraud score ≥ 0.70 goes to SIU; estimate ÷ ACV ≥ 0.75 goes to
  the total-loss appraiser. Routing always wins over approval.
- **Confirmation:** every card carries the licensed-adjuster confirmation
  line; a denial or a figure above $25,000 also needs a senior adjuster.
