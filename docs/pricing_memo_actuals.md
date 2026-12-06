# Pricing memo: W5 actuals against the SoW estimates (SoW D1, Part 2 update)

**Version:** 1.0, 2026-12-06. It compares the SoW's pricing memo (Part 2,
2026-10-07) with what the build measured.
**Audience:** the client sponsor and CFO, and course evaluators.
**Labels used below:**
- **Measured:** recorded by the project's own tools (evaluation reports and
  the budget ledger).
- **Estimate:** calculated from list prices or configuration. It is not an
  invoice or a billing export.
- **Not available:** no data was collected.

## Fees (time and materials, cap $64,500)

**Not available.** Hours weren't logged against the SoW's fee build-up
(FDE 180 h, evaluation engineer 60 h, engagement manager 18 h), so no actual
fee figure is claimed. This is a capstone build; no invoices were issued.

## Pass-through costs (SoW estimate about $740; cap $1,500)

| Item | SoW estimate | W5 figure | Basis |
|---|---|---|---|
| Model: evaluation runs | $180 (small model, about 60 runs) + $315 (demo model, about 15 runs) | **≈ $2.79** (all recorded paid evaluation and verification runs, including CI gate runs #17 and #31) | **Measured** budget ledger (`docs/live_evaluation_runs.md`). One 150-case run on `gpt-4o-mini` costs **$0.1757** (run #31) |
| Model: development and demos | $200 allowance | Included in the ledger figure above where recorded | **Measured**, ledger only. **Not reconciled** with the OpenAI account's total usage, which may include unrecorded development calls |
| Hosting: ECS Express (0.5 vCPU / 1 GB, 1 task) plus a load balancer | $25 (EC2 t2.medium) | about $1.5–2 per day while running | **Estimate** from list prices; only for the grading window |
| MCP Lambda, SSM, ECR, CloudWatch | $20 | Alarms about $0.70 a month (7 billable alarm metrics); Lambda, SSM (Standard parameters), ECR storage and logs a few cents to a few dollars | **Estimate** (`aws/DEPLOYMENT.md`, monitoring cost) |
| Domain `claimadvisor.ai` | not in the SoW | Owner-paid; not recorded here | **Not available** |

**Totals:** model spend **measured** at about $2.79, against an estimate of
$695 for model costs. Cloud spend is an **estimate**, well under $100 for the
pilot window. The $1,500 pass-through cap was not approached.

**Why model costs were far lower:**
- the pilot evaluated on `gpt-4o-mini` at temperature 0;
- some requests involve no model call at all: in run #31, 23 of 150 had no
  model execution (127 did). Those 23 include requests refused by RBAC and
  claims decided by the deterministic rules alone;
- per-claim token use was below the SoW's assumption.

## Per-claim model cost

| Measure | SoW assumption | Measured (run #31) |
|---|---|---|
| Small model, per claim | about $0.02 | **$0.0012** average over all 150 requests |
| Per model-executed request | n/a | **$0.0014** |
| Per completed model-assisted card | about $0.14 on the demo-tier model | **$0.0016** (`gpt-4o-mini`) |

Basis: recorded token usage × `evals/config/pricing.json`; embeddings
estimated; no cached-token discount.

## Production run-cost line (for the CFO; not part of this SoW)

The SoW estimated about **$945 a month** (model $545 + hosting $400), or
about $0.24 per claim, at 3,880 claims a month. With the **measured**
per-claim model cost:

| Item | Calculation | Monthly |
|---|---|---|
| Model calls | 3,880 × $0.0016 (measured, `gpt-4o-mini`) | **≈ $6** (estimate, from measured unit cost) |
| Hosting | the SoW's $400 assumption is not re-measured; the pilot footprint is ≈ $45–60 a month (**estimate**) | $45–400 |

Production would need its own sizing: more than one task, persistent usage
counters, and the real CMS. **The model choice drives the model line;**
these figures hold only for `gpt-4o-mini`.

## Break-even

The SoW's break-even needs about 0.3 minutes saved per claim to cover the run
cost, or about 2 minutes to also pay back the fees within 12 months. **The
pilot didn't measure first-decision time for pilot adjusters** (W5 was to
report it), so no time-saving claim is made. With the lower measured model
cost, the run-cost break-even would be lower than the SoW's 0.3 minutes. That
depends on hosting, and it is an estimate, not a result.

## Assumptions check (SoW Part 2)

| Assumption | Held? |
|---|---|
| Scope exactly SoW §2 | Yes for the deliverables. Step 11.5 enhancements were added with owner approval (see `docs/risk_register_w5.md`, R5) |
| Mock systems serve the de-identified export | Yes |
| Label owner gives 2 hours a week | **Not met in this capstone.** The synthetic labels await client approval |
| AWS permissions available by W2 | Partly: lab guardrails (W1); the JWT fallback was used (DEC-012); the pilot ran in the owner's account |
| Policy manual frozen at 12 clauses | Yes |
| One model vendor (OpenAI) | Yes |
