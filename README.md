# claimsense-ai: AI Claim Advisor

ClaimSense AI (public name **AI Claim Advisor**) is a multi-agent claims recommendation system with
deterministic controls, evidence-grounded reasoning and mandatory human confirmation.

It drafts a first-decision **recommendation** for auto physical-damage claims: approve, deny, refer
for adjuster review, or route to a specialist. It shows the figures, the reasoning and the policy
citations. A licensed adjuster confirms every outcome. The system never approves, denies, pays or
writes to the claims system itself (ADR-003, CLS-PAY-012). It was built for the Interview Kickstart
FDE capstone; the client scenario is AutoSure Insurance, and all data is synthetic.

**Start here:** [docs/HANDOVER.md](docs/HANDOVER.md), the handover index for evaluators.

## Status (final submission, 2026-12-07)

| Area | Status |
|---|---|
| **Live application** | **https://claimadvisor.ai**, on Amazon ECS Express Mode. Production release **`cc9aa7f`**, image `sha256:1b310ba5…`, gated by CI run #31. The MCP server runs on AWS Lambda (contract `claimsense-mcp-2.1`) |
| Four AI agents | Document Reader, Coverage, Fraud/SIU and Final Recommendation (OpenAI Agents SDK; `gpt-4o-mini-2024-07-18`, temperature 0), orchestrated by `claimsense_agents/run_claim_workflow.py` |
| Deterministic business rules | The DEC-009 gate order, net payable and total-loss ratio in exact Decimal arithmetic; mandatory routes (SIU, total loss) and senior confirmation (`services/business_rules.py`) |
| AI guardrails | Output validation (figures, document IDs, clause citations, decision claims, cross-record references), input screening, approval only from **validated** AI analysis, rejected AI text withheld (ADR-031), a confirmation line on every card, no write tools, a per-user daily quota |
| RAG | ChromaDB over the 12-clause AutoSure policy manual (`text-embedding-3-small`); coverage citations limited to the clauses retrieved for that claim |
| MCP | The single audited data path. The user's own JWT is verified again and claim access re-checked on every tool call; one audit record per call |
| Security and RBAC | JWT (HS256), Argon2 passwords, two-layer RBAC (API and MCP) for the four CMS groups, secrets in SSM, security headers and CSP on the console |
| Automated tests | Local: **2,058 passed**. GitHub CI: **2,056 passed, 2 skipped, 0 failed** (run 47663326237 on `3a43dd8`; the 2 skips need a local Lambda build) |
| AI evaluation | CI gate run #31 on the released code: **147/150 (98%)**, instructor cases **22/22**, **0 false approvals** in evaluated cases. The final 3 × 150 series passed (combined p95 16.1 s). [Run log](docs/live_evaluation_runs.md) |
| CI/CD | `test` → `eval-gate` (live 150-case evaluation inside the release image) → `publish` (the same image to ECR by commit SHA, through OIDC). A failed or skipped gate never publishes |
| Operations | CloudWatch dashboard, alarms A1–A4 with SNS; incident drill and **container-image rollback** rehearsed on production; [runbook](docs/runbook.md) |
| Local stack | `docker compose up --build` ([compose.yaml](compose.yaml)), verified at runtime |
| Client-dependent items | **Not completed:** AC-1 sign-off, client approval of the synthetic labels, the D8 handover session and the AC-9 walk-through. See the [traceability matrix](docs/requirements_traceability_matrix.md) |

**Release and submission commits:**
- **`cc9aa7f`** is the application release: built once, evaluated, published and running in
  production.
- Later commits (`00653f1`, the final submission commit) change only documentation, evidence, the
  compose file, tests and the deployment template's digest pin. **The application code is the same
  as `cc9aa7f`.**

## Architecture

```mermaid
flowchart LR
  U["Adjuster (browser)"] -->|"HTTPS"| DNS["claimadvisor.ai<br/>(Cloudflare DNS)"]
  DNS --> ALB["Load balancer, ACM TLS<br/>(ECS Express Mode)"]
  subgraph ECS["ECS Express service (1 task, 0.5 vCPU / 1 GB)"]
    API["FastAPI + console<br/>JWT → RBAC → quota"]
    WF["Workflow: business rules<br/>+ 4 agents + validation"]
    RAG["RAG: ChromaDB index<br/>(built into the image)"]
    API --> WF --> RAG
  end
  ALB --> API
  WF -->|"user's JWT over HTTPS"| MCP["MCP server on AWS Lambda<br/>JWT verify → claim RBAC → data<br/>(contract 2.1)"]
  MCP --> DATA[("Synthetic claims,<br/>policies, PDFs")]
  WF -.-> OAI[("OpenAI API")]
  SSM[("SSM: OpenAI key, JWT secret,<br/>password hashes, quota setting")] -.-> API
  SSM -.-> MCP
  API -.-> CW[("CloudWatch: logs, audit,<br/>dashboard, alarms → SNS")]
  MCP -.-> CW
  GH["GitHub Actions:<br/>test → eval gate → publish"] --> ECR[("ECR: claimsense/agents:&lt;SHA&gt;")]
  ECR -.->|"deployed by digest"| ECS
```

Trust boundaries (ADR-002, ADR-009 … ADR-014):

1. **API:** verifies the JWT, then the user's role and the per-claim access
   decision. Denied requests never reach MCP, RAG or the agents.
2. **MCP server:** verifies the *same user's* JWT again and re-checks claim
   access on every tool call (defence in depth); writes the audit record.
3. **Models:** receive claim facts only, never the requester's identity,
   holder names or the access map (ADR-012).
4. **Adjuster:** confirms every recommendation (ADR-003).

### Repository layout

| Path | Purpose |
|---|---|
| `api/main.py` | FastAPI app: health, token, claims, recommendation, PDF, policy clauses, administration (`/admin/quota`), console |
| `app/console/` | AI Claim Advisor web console (plain JavaScript, strict CSP) |
| `services/auth.py`, `rbac.py`, `admin.py` | Argon2 and JWT; role and per-claim access; administrator allowlist |
| `services/business_rules.py` | DEC-009 gates, net payable, total-loss ratio (exact Decimal) |
| `services/recommendation_policy.py`, `output_validator.py`, `policy_exceptions.py`, `evidence_checks.py` | Rules and AI combination, AI output validation, policy exceptions, document field checks |
| `services/quota.py`, `quota_settings.py` | Per-user daily quota; administrator setting in SSM (fails closed) |
| `services/model_config.py`, `model_input.py` | Pinned models; removing sensitive fields from model input |
| `services/access_audit.py`, `request_log.py`, `request_context.py` | Audit records, request metrics and MCP timing, per-request context |
| `claimsense_agents/` | Workflow (`run_claim_workflow.py`) and the four agents |
| `retrieval/` | RAG ingest and search |
| `mcp_server/`, `mcp_client/` | MCP tools with JWT, RBAC and audit (stdio and HTTP); client with contract checks |
| `claimsense_eval/`, `evals/` | Evaluation runner, scoring, gate and reports; the 150-case dataset |
| `data/instructor/` | Synthetic AutoSure data: claims, policies, 74 claim PDFs, policy manual |
| `tests/` | 2,058 offline tests (OpenAI blocked) |
| `scripts/` | Credentials, tokens, live evaluation, log scan, Lambda build |
| `aws/` | Lambda deployment, ECS service template, IAM, CloudWatch, [DEPLOYMENT.md](aws/DEPLOYMENT.md) |
| `docs/` | Handover index, runbook, reports, evidence, traceability (see [docs/HANDOVER.md](docs/HANDOVER.md)) |
| `Dockerfile`, `compose.yaml`, `.github/workflows/ci.yml` | Release image, local stack, CI/CD |

## Setup from a fresh clone

You use **your own** OpenAI key, JWT secret and demo passwords. No secret is
stored in the repository.

```bash
git clone <repository-url> && cd claimsense-ai
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1. Secrets file (git-ignored). Add your OpenAI key with an editor, then a JWT secret:
echo "OPENAI_API_KEY=<your key>" > .env       # or edit .env by hand
python -c "import secrets; print('CLAIMSENSE_JWT_SECRET=' + secrets.token_urlsafe(48))" >> .env
chmod 600 .env

# 2. Demo logins for the five instructor users (hidden password prompts):
python scripts/create_demo_credentials.py     # -> secrets/demo_credentials.json (git-ignored)

# 3. RAG index over the 12-clause policy corpus (small OpenAI embedding cost):
python retrieval/ingest.py                    # -> chroma_db/ (git-ignored)
```

**Two kinds of JWT secret.** Keep them separate:

| Variable | Used by | Needed for |
|---|---|---|
| `CLAIMSENSE_JWT_SECRET` (generic) | The local API, CLI, `get_token.py`, local MCP server and Docker containers | Everything in this README except AWS deployment |
| `CLAIMSENSE_JWT_SECRET_<TARGET>`, e.g. `CLAIMSENSE_JWT_SECRET_PERSONAL` | Only `aws/deploy_mcp_lambda.py` and `aws/collect_evidence.py` | Signing tokens for one deployed AWS account (its copy lives in that account's SSM) |

The target-specific secret is **not** used by the local API, CLI or Docker,
and the generic one is never sent to AWS. If you have only a target secret,
add a generic one for local use with the command in step 1 above (it appends
a new line and never changes existing values). See
[aws/DEPLOYMENT.md](aws/DEPLOYMENT.md) for target secrets.

**Claim PDFs.** The instructor's 74 synthetic claim documents (every page marked
"SYNTHETIC DOCUMENT · fictional data ... not a real record") are committed at
`data/instructor/session_pack/synthetic_documents/claims/<CLAIM_ID>/*.pdf`, so a
clean checkout, CI and the release image can serve them (ADR-032). IK
Operations confirmed in writing on 2026-12-10 that this repository may be
published with the instructor-provided synthetic claim and policy data,
datasets and evaluation cases (ADR-034). The rest of the session pack (SoW,
console, CSVs, policy PDFs, zip) stays out of git.
`python scripts/check_instructor_documents.py` confirms all 74 are present.
Without them, the document tool still lists the claim's document inventory but
with no text; the agents are skipped (`claim_document_text_unavailable`) and the
recommendation comes from the business rules alone (`engine: rules`). The
Lambda build requires them.

Users and roles come from `data/instructor/claimsense_data.json`:
`alice`, `david` (adjuster), `bob` (senior-adjuster), `carol`
(fraud-investigator), `eve` (total-loss-appraiser).

## Running locally

### API and the two-user test (AC-5)

```bash
uvicorn api.main:app --reload            # http://127.0.0.1:8000  (OpenAPI UI at /docs)
```

```bash
token() {  # prompts for the password; prints only the token
  read -s -p "Password for $1: " PW; echo >&2
  curl -s -X POST http://127.0.0.1:8000/token -d "username=$1" --data-urlencode "password=$PW" \
    | python -c "import sys, json; print(json.load(sys.stdin)['access_token'])"
  unset PW
}
ALICE=$(token alice); BOB=$(token bob)

curl -s -o /dev/null -w "alice: %{http_code}\n" -X POST \
  http://127.0.0.1:8000/claims/CLM-2024-2019/recommendation -H "Authorization: Bearer $ALICE"   # 403
curl -s -w "\nbob: %{http_code}\n" -X POST \
  http://127.0.0.1:8000/claims/CLM-2024-2019/recommendation -H "Authorization: Bearer $BOB"     # 200 (runs the agents)
```

`CLM-2024-2019` is assigned to david: the instructor data denies alice and
allows bob (senior adjusters may read every claim).

### CLI and MCP smoke test (real user JWT required)

```bash
export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)   # hidden password prompt
python -m claimsense_agents.run_claim_workflow CLM-2024-2019        # rules + agents workflow
python -m mcp_client.test_client                                     # lists tools, fetches CLM-2024-1800
```

There is no bypass or service token: without `CLAIMSENSE_ACCESS_TOKEN` the CLI
exits; with a forged or unauthorized token the MCP server refuses. Tokens
expire after 30 minutes.

### MCP over HTTP locally

```bash
set -a; . ./.env; set +a                  # the HTTP app reads the secret from the environment
uvicorn mcp_server.http_app:app --host 127.0.0.1 --port 8080
# in another shell:
export CLAIMSENSE_MCP_URL=http://127.0.0.1:8080/mcp     # API, CLI and smoke test now use HTTP
```

## Docker

The image (Python 3.14.2, the accepted evaluation environment) contains the
code, the instructor data and PDFs, and the RAG index (`chroma_db/`, built
from the public corpus by `retrieval/ingest.py` before the build), but **no
secrets**: `.env`, `secrets/`, `logs/`, `reports/`, `build/`, `aws/evidence/`,
personal AWS target settings, host bytecode and macOS metadata are excluded by
`.dockerignore`. Containers use the **generic** `CLAIMSENSE_JWT_SECRET` (see
"Two kinds of JWT secret" above), passed at run time. Its default command is
the FastAPI runtime (`uvicorn api.main:app` on port 8000). The build applies Debian security updates to the OS layer (`apt-get upgrade`); Python and its pinned packages are unchanged.

**One command (SoW D2): `docker compose up --build`.** [`compose.yaml`](compose.yaml) runs the same
image, with the MCP server inside the container over stdio, so no AWS access is needed. The console is
at `http://127.0.0.1:8000/`.
- **What enters the container:** only the named variables. `.env` must define the generic
  `CLAIMSENSE_JWT_SECRET` (a per-target secret such as `CLAIMSENSE_JWT_SECRET_PERSONAL` is **not**
  passed in) and, for recommendations only, `OPENAI_API_KEY`.
- **Also needed:** `secrets/demo_credentials.json` (from `scripts/create_demo_credentials.py`) and the
  `chroma_db/` index (from `retrieval/ingest.py`).
- **Local settings:** the quota setting is kept in memory, never in SSM; `bob` is the local
  administrator.

Verified on 2026-12-06 (local build, temporary credentials, no OpenAI key, no recommendations):
health 200; sign-in; claim read 200 through the local MCP server (`mcp_timing` transport `stdio`,
3 `mcp_call` audit records in the container); another adjuster's claim 403; the retrieval index has
12 clauses inside the container; no AWS or production variables in the container; no `.env` or
`secrets/` in the image. Then `docker compose down`.

```bash
docker build --build-arg SOURCE_COMMIT=$(git rev-parse HEAD) -t claimsense-ai .

# API in a container (secrets from your .env; demo password hashes mounted read-only):
docker run --rm -p 8000:8000 --env-file .env -v "$PWD/secrets:/app/secrets:ro" claimsense-ai

# MCP smoke test in a container:
set -a; . ./.env; set +a
export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)
docker run --rm -e CLAIMSENSE_JWT_SECRET -e CLAIMSENSE_ACCESS_TOKEN claimsense-ai python -m mcp_client.test_client
```

## Live deployment

**https://claimadvisor.ai**: AI Claim Advisor on Amazon ECS Express Mode (the gated release image
built from `cc9aa7f`, CI gate run #31, pinned by digest `sha256:1b310ba5…`), with the MCP server on
AWS Lambda. Evaluator accounts as in [docs/demo_guide.md](docs/demo_guide.md); passwords are
provided separately. Deployment record: [aws/DEPLOYMENT.md](aws/DEPLOYMENT.md).

Final submission documents:
- [requirements traceability](docs/requirements_traceability_matrix.md);
- [known limitations and accepted risks](docs/known_limitations.md);
- [operational runbook (D8)](docs/runbook.md);
- [incident drill and image-rollback report (D7, AC-8)](docs/incident_drill_report.md);
- [W5 risk register](docs/risk_register_w5.md) and [pricing actuals (D1)](docs/pricing_memo_actuals.md);
- [evaluation runs](docs/live_evaluation_runs.md);
- [performance report](docs/performance_report.md).

## Evaluator console (ADR-033)

Run the API (or the Docker image) and open `http://127.0.0.1:8000/`. Sign in as
`alice`, `bob`, `carol`, `david` or `eve`, pick an authorized claim, check its
documents and generate a recommendation. See
[docs/demo_guide.md](docs/demo_guide.md) for sample claims of every outcome and
how to verify them.

- The claim list, claim details and PDFs are subject to the same JWT, two-layer
  RBAC and audit as recommendations; details and PDFs come through MCP
  (contract 2.1).
- PDFs: only for `CLAIMSENSE_DOCUMENT_VIEWERS` (default: the five instructor
  accounts), and only for OCR-Completed inventory documents.
- Daily recommendation quota (Step 11.5): **per user, per UTC day**, default
  100, enforced on the server with a 429 before any MCP, RAG or model call.
  The usage counters are kept in memory and reset on restart.
- Administrators (`CLAIMSENSE_ADMIN_USERS`, comma-separated; unset means
  nobody) see the usage and can change the limit under **Administration**
  (`GET`/`PUT /admin/quota`, a whole number from 0 to 100; 0 disables new
  recommendations). This grants no claim access. Every change is audited with
  the old and new value.
- With `CLAIMSENSE_QUOTA_PARAMETER` set (the deployment), the limit is read
  only from that SSM parameter and survives restarts. If no valid value can be
  read, new recommendations are blocked (503); sign-in and claim reading keep
  working. Without it, the limit is in memory
  (`CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA` until an administrator changes it).

## CI/CD: build -> eval gate -> ECR (SoW D4, ADR-032)

`.github/workflows/ci.yml` has three jobs:

| Job | When | What |
|---|---|---|
| `test` | every push and pull request | offline test suite (OpenAI blocked) and an image build smoke test; no secrets |
| `eval-gate` | manual run (**Run workflow**) on `main` only | builds the retrieval index and the release image **once**, runs the live 150-case evaluation **inside that image** (`run_live_evaluation.py run --allow-live --budget 1.60`), then `run_live_evaluation.py check`: any mandatory threshold not met fails the job; uploads the evaluation report as evidence |
| `publish` | only when `eval-gate` succeeded | loads the **same** image (image id and commit label verified, no rebuild), signs in to AWS through GitHub OIDC and pushes `claimsense/agents:<commit SHA>` to ECR (immutable tags, scan on push) |

A failed, cancelled or skipped gate never publishes. A live run costs about
$0.18; the cap of $1.60 is the smallest the runner's pre-start estimate
accepts for 150 cases (150 x $0.01). Each run's spend is added to the
evaluation ledger (`docs/live_evaluation_runs.md`). The formal acceptance
record remains the three-repetition evaluation (AC-10, contract
determinism); the CI gate checks each release against the per-run
thresholds.

**One-time setup** (repository owner):
- GitHub environment `release`, deployment branches limited to `main`, with
  secrets `OPENAI_API_KEY` and `AWS_ECR_PUSH_ROLE_ARN` and variable `AWS_REGION`.
- AWS: the ECR repository and the OIDC push role (`aws/DEPLOYMENT.md`,
  "CI image registry"; policies in `aws/iam/`).

## Authentication and RBAC

- **Login**: `POST /token` (OAuth2 password form). Passwords are checked
  against Argon2id hashes in `secrets/demo_credentials.json`; unknown users and
  wrong passwords get the same 401.
- **Token**: HS256 JWT signed with `CLAIMSENSE_JWT_SECRET`, 30 minutes, claims
  `sub`, `iss`, `iat`, `exp`, plus `cognito:groups` and `group`
  (informational only - never used to authorize).
- **Verification** (API and MCP): signature, `HS256` only, issuer, expiry and
  required claims; missing/expired/forged tokens → **401**.
- **Authorization** (two layers, both from the instructor data):
  1. the user's group must be one of the four CMS groups with
     `claims:recommend`;
  2. the claim's `access[user].allowed` must be `true`.
  Anything unknown is denied. Denials return a generic
  **403 "Access to this claim is denied."**; the detailed reason goes only to
  the audit log.
- **MCP**: every tool (`get_claim`, `get_policy`, `get_documents`) verifies the
  forwarded JWT and the claim access itself. `get_policy` takes a `claim_id`
  and only returns the policy of a readable claim (DEC-013).
- **Contract v2** (ADR-017): the tools return contract fields only - no holder
  name, access map, assigned adjuster or uploader. `get_documents` returns
  `{contract_version, claim_id, documents, count}`; a document's text is `null`
  unless its OCR status is `Completed`, and holder names are redacted on the
  server. The client rejects any other contract version or shape
  (`MCPContractError`), so an outdated server stops the request.

## How a recommendation is made

1. MCP returns the claim, policy and document inventory (JWT, RBAC and audit
   at the MCP boundary).
2. The business rules apply the DEC-009 gates and compute net payable and the
   total-loss ratio. Mandatory outcomes (SIU or total-loss route, coverage
   denial, review) can never be weakened by the AI.
3. The agents run (skipped for confirmed denials); figures are passed to them
   as authoritative. Their outputs are validated (amounts, document ids,
   citations, personal data, decision wording) before use.
4. Deterministic combination: `approve` is possible only for a claim that
   passed every rule and has validated AI analysis with no concerns (DA-1),
   including the Document Reader's two affirmative, document-cited assessments:
   the damage is consistent with the incident (ADR-028) and the incident accounts
   agree (ADR-029).
   Model failure or invalid output falls back to the rules (`engine: rules`).

Each card carries `decision` (approve / deny / flag_review / route_specialist),
`specialist_route`, `engine`, `gate_fired`, the rule figures, AI citations and
rule-source clauses separately, `pending_documents`, `senior_confirmation_reasons`
(every denial; net payable above $25,000) and a confirmation line. The legacy
`recommendation` code (ADR-006) is kept. Every outcome is a recommendation for
a licensed adjuster to confirm.

## MCP configuration

| Setting | stdio (default) | HTTP |
|---|---|---|
| Selected by | `CLAIMSENSE_MCP_URL` unset | `CLAIMSENSE_MCP_URL=https://…/mcp` (plain http only for localhost) |
| Server | subprocess `mcp_server/server.py` | `mcp_server/http_app.py` (stateless JSON Streamable HTTP) |
| User JWT travels in | MCP request meta `claimsense/access_token` | `Authorization: Bearer` header (a different token in meta is rejected) |
| Request ID | meta `claimsense/request_id` | same |
| Host check | n/a | `CLAIMSENSE_MCP_ALLOWED_HOSTS` (others get 421; browser `Origin` gets 403) |
| Audit output | file (`CLAIMSENSE_ACCESS_AUDIT_FILE`) | file, or stdout with `CLAIMSENSE_ACCESS_AUDIT_SINK=stdout` (Lambda) |

Errors use the SoW contract shape
`{"error": {"code": "UNAUTHENTICATED|FORBIDDEN|INTERNAL", "message": …, "request_id": …, "retryable": false}}`.
The API maps MCP `UNAUTHENTICATED`/`FORBIDDEN` to 401/403; an incompatible MCP
server gives a generic 500, audited as `MCPContractError`. Only three of the
contract's six tools exist (deviation G-07, retained for now; see the RTM).

## Audit logging and observability

| Log | Content |
|---|---|
| `logs/access_audit.jsonl` (or CloudWatch on Lambda) | One JSON line per login, token failure, authorization decision, workflow run and **MCP call**: `timestamp, request_id, user_id, user_group, tool, resource_id, result (allowed/denied/error), reason, contract_version`, plus `event`, `action`, `reason_code`, `duration_ms`, and for workflow runs `decision, specialist_route, engine, gate_fired` |
| stdout, logger `claimsense.request` | One line per HTTP request: `request_id, method, path, status, duration_ms` (error rate and latency) |
| `logs/claim_audit.jsonl` | Decision log: codes and ids only (decision, engine, gate, rule reason codes, concerns, validation status, model version); never model text or document content |

Never logged: passwords, JWTs, the JWT secret, query strings, request bodies,
claim contents. `python scripts/scan_logs.py [files…]` checks logs for holder
names, VINs, claim text, JWTs, Argon2 hashes, API keys and known secrets
(read-only; never prints the values).

## Testing

```bash
OPENAI_API_KEY=test-key-not-real OPENAI_BASE_URL=http://127.0.0.1:9 python -m pytest tests/ -q
```

**Latest results:** 2,058 passed locally (GitHub Codespaces, Python 3.14.2); GitHub CI run
47663326237: 2,056 passed, 2 skipped (they need a local Lambda build), 0 failed. Tests create their own
temporary JWT secrets, credentials and audit files; agents and RAG are mocked;
the OpenAI variables above make any unmocked call fail locally. Coverage
includes: 401 cases (missing, expired, forged, `alg: none`, wrong issuer),
AC-5, AC-6, the 100-case RBAC matrix through the API and 200 calls inside MCP,
JWT forwarding and concurrency isolation, MCP over real HTTP, model-input
redaction, audit fields, log scanning, Lambda packaging, the SSM loader, and
the AWS scripts against a fake AWS CLI. Step 5.3 added: the DEC-009 rules and
the 22 instructor labels (rules only), every rules + AI combination with
mocked agents, output validation, the renewal exception, OCR suppression at
the MCP server, contract v2 compatibility, senior confirmation, the decision-log
privacy check and all 100 access labels against the contract rules. These are
software tests; model behaviour is measured by the evaluation suite
(`python -m claimsense_eval`, see `docs/evaluation_framework_design.md`).

### Live evaluation runs (Step 5.7B.3B)

`scripts/run_live_evaluation.py` runs the 150-case evaluation with a checkpoint after every case, detached from the terminal, with a single-run lock and a budget; `scripts/analyse_live_evaluation.py` summarises a finished run. Commands, the run log and the evidence files: `docs/live_evaluation_runs.md`.

### Live integration smoke test (Step 5.7B.3A)

`scripts/live_integration_smoke.py` checks the whole application path in one
process: 1 + 5 sequential + 3 concurrent authorized claims, 1 unauthorized
request, then graceful shutdown. It checks HTTP statuses, event-loop and
HTTP-client lifecycle, provider response ids, request and RBAC isolation, that
the unauthorized request reaches neither MCP nor the model, that SDK tracing is
off, shutdown cleanup, bounded resources, queue-wait and execution timing, the
budget and evidence privacy. It tests integration, not AI quality.

```bash
# No network, no cost: the local simulated OpenAI server (retrieval fixed).
python scripts/live_integration_smoke.py --simulate

# REAL OpenAI calls (about $0.01-0.02 per run; needs a clean committed tree and
# OPENAI_API_KEY in the environment or .env; the key is never printed):
python scripts/live_integration_smoke.py --allow-live --budget 1.00 [--out DIR]
```

Evidence goes to `reports/smoke-<UTC timestamp>/` (git-ignored; `--out` must
not exist): `smoke.json` (checks, codes, timings, costs; no prompts, model
prose, document text, tokens or names), `console.log`, and this run's own
`access_audit.jsonl` and `decision_log.jsonl`. The real `logs/` are never
written. Exit code 0 means every check passed, 1 a check failed, and 2 the
run did not start (no mode, budget too low, `--out` exists, dirty tree or no
key).

## AWS Lambda deployment

Full guide: **[aws/DEPLOYMENT.md](aws/DEPLOYMENT.md)** (sign-in, targets,
permissions, rollback, cleanup).

```bash
python scripts/build_mcp_lambda.py --smoke-python /usr/bin/python3.12   # ZIP: 33.5 MB zipped, 86.8 MB unzipped
python aws/deploy_mcp_lambda.py --target personal                        # plan only, no AWS calls
python aws/deploy_mcp_lambda.py --target personal --apply                # deploy (type the account's last 4 digits)
python aws/collect_evidence.py --target personal --ac5-ac6               # AC-5 / AC-6 evidence
```

- **What this section covers**: the MCP server, as a ZIP Lambda (Python 3.12,
  x86_64, 512 MB, 30 s) with the AWS Lambda Web Adapter layer, a Function URL,
  the JWT secret in SSM SecureString, an execution role limited to its logs
  and that one parameter, and a CloudWatch log group with 90-day retention.
  The API, console, agents and RAG run in the ECS Express service (see "Live deployment" and
  [aws/DEPLOYMENT.md](aws/DEPLOYMENT.md)).
- **Targets**: `--target personal` / `--target ik` select the AWS CLI profile,
  region, the target's own JWT secret and demo logins. The same ZIP and code
  deploy to any account. Every deploy shows the signed-in account (masked),
  refuses root and any account other than the pinned one, and needs the
  account's last 4 digits.

### Deployment result (24 November 2026)

> **Outdated since Step 5.3E.** This deployment serves MCP contract v1. The
> current client refuses it (`MCPContractError`) until the ZIP is rebuilt and
> redeployed; see [docs/mcp_deployment_compatibility.md](docs/mcp_deployment_compatibility.md).
> **Resolved:** redeployed with contract 2.1 on 2026-12-04 (reserved concurrency 5), with AC-5 and
> AC-6 re-collected live ([aws/DEPLOYMENT.md](aws/DEPLOYMENT.md)).

Deployed to the author's personal AWS account in `us-east-1` with temporary
credentials (`aws login`, MFA) for an IAM user holding
`aws/iam/claimsense-deployer-policy.json`.

- First attempt **stopped safely** at the concurrency step: the new account's
  Lambda quota (10) could not reserve capacity, so no public URL was created.
  After a quota increase the second run completed all eight steps.
- Live checks on the Function URL: adapter and app start (cold start ~4 s),
  `tools/list` exposes only `claim_id`; bob receives claim, policy and 5
  documents; alice gets `FORBIDDEN`; missing, forged, expired and non-Bearer
  credentials get `UNAUTHENTICATED`; denied responses contain no claim data;
  a browser `Origin` gets 403; the MCP smoke client works over HTTPS.
- **AC-5: PASS** - alice 403, bob 200, through the local API using the Lambda.
- **AC-6: PASS** - CloudWatch holds exactly one record for each of bob's three
  MCP calls (`user_id bob`, group `senior-adjuster`, `CLM-2024-2019`,
  `allowed`) and none for alice. Log scan of the CloudWatch export and local
  logs: 0 findings.

> **Disclosure.** For the AC-5/AC-6 evidence run, alice's and bob's tokens were
> **issued directly with the target's JWT secret** instead of through the
> password login (the passwords are private to the account owner), and the
> **AI agents were mocked** (deterministic fallback, so bob's result was
> `NEEDS_REVIEW` and no OpenAI calls were made). Every MCP call, JWT check,
> RBAC decision and CloudWatch record was real. Password login is covered by
> the automated tests; `python aws/collect_evidence.py --target personal --ac5-ac6`
> repeats the run with password prompts, and `--with-agents` uses the real agents.

**Evidence** (git-ignored, kept locally with masked account details):
`aws/evidence/personal/<timestamp>/deploy.log` for each deploy attempt, and
`configuration.json`, `ac5_ac6.json`, `cloudwatch_mcp_audit.jsonl` for the
evidence run.

### Concurrency, cost and emergency stop

- **Reserved concurrency 5 is mandatory** (2 until Step 5.9): the deploy sets it, reads it back,
  and stops *before* creating the public URL if AWS refuses it. There is no
  bypass option.
- **Cost**: about $0/month at capstone volumes (Lambda free tier, a few KB of
  logs, free standard SSM parameter, AWS-managed KMS key). The public URL can
  be called by anyone, but every MCP tool requires a valid user JWT and the
  concurrency cap limits load; an AWS Budgets alert is recommended.
- **Emergency stop** (blocks all requests immediately):
  `aws lambda put-function-concurrency --function-name claimsense-mcp --reserved-concurrent-executions 0 --profile claimsense-<target> --region us-east-1`
- **Cleanup**: see [aws/DEPLOYMENT.md](aws/DEPLOYMENT.md#cleanup---delete-everything-in-one-account-not-run-automatically).

### Before deploying to the IK lab account

The deployer policy lets its holder write **any** inline policy onto the
`claimsense-mcp-lambda` role, pass that role to Lambda and upload code that runs
as it - a privilege-escalation path. Acceptable in a personal account whose
owner is already administrator; **tighten it before asking IK to grant it**
(a permissions boundary on the role, or an administrator-created role so the
deployer needs no IAM write access). The delete actions could also move to a
separate cleanup policy.

## Configuration reference

| Variable | Used by | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | agents, RAG | OpenAI access (`OPENAI_MODEL` is not read; models are set in `services/model_config.py`) |
| `CLAIMSENSE_JWT_SECRET` | API, MCP, CLI, Docker | Generic HS256 signing secret for local use, ≥ 32 bytes |
| `CLAIMSENSE_CREDENTIALS_FILE` | login | Demo password hashes (default `secrets/demo_credentials.json`) |
| `CLAIMSENSE_ACCESS_TOKEN` | CLI, smoke test | A real user's JWT (`scripts/get_token.py`) |
| `CLAIMSENSE_MCP_URL` | MCP client | Use HTTP instead of stdio |
| `CLAIMSENSE_MCP_ALLOWED_HOSTS` | HTTP MCP server | Accepted Host headers (default `127.0.0.1:*,localhost:*`) |
| `CLAIMSENSE_ACCESS_AUDIT_FILE` / `_SINK` | audit | File path / `file` or `stdout` |
| `CLAIMSENSE_JWT_SECRET_SSM_PARAM` | Lambda | SSM parameter name holding the secret |
| `CLAIMSENSE_JWT_SECRET_<TARGET>` | deploy and evidence scripts only | Each AWS target's own secret (e.g. `_PERSONAL`, `_IK`); not used locally |

## Known gaps and limitations

The complete, current list is in **[docs/known_limitations.md](docs/known_limitations.md)**. The most
important items:

- **Model end of life:** OpenAI shuts down the pinned `gpt-4o-mini-2024-07-18` on
  **2027-01-14** (RTM G-22). After that, every recommendation falls back to the deterministic
  rules. Nothing can be approved (approval needs validated AI analysis), and the evaluation results
  no longer apply. Migration, a regression evaluation and redeployment are post-submission work.
  Grading should finish before that date.
- **Client-dependent acceptance items not completed:** AC-1 sign-off; client approval of the 128
  synthetic labels; the D8 handover session; the AC-9 runbook walk-through by client staff.
- **Model behaviour (fail-safe):** clear-case acceptance 90.9% in run #31 (threshold 90%);
  validator rejections 7.1% (G-30); SYN-COV-005 always goes to review (G-32); narrative evidence is
  judged by the agents (G-31); the contract's determinism requirement is not met and is disclosed
  (ADR-030). No false approvals were observed.
- **Design deviations:**
  - vector retrieval instead of BM25 (G-09);
  - three of the six contract tools and untyped contract values (G-07, G-08);
  - the registry is in the project's own AWS account;
  - ADR-008's Bedrock AgentCore target is not used: the agents run in the ECS container.
- **Operations:**
  - one ECS task, with in-memory usage counters;
  - the first claim read after idle takes about 5 s (suspected Lambda cold starts);
  - A1 detects in about 10 minutes by design;
  - four accepted HIGH CVEs in `util-linux` (no Debian fix yet);
  - the rollback retained the task role (`docs/incident_drill_report.md`).
- **Deployer IAM policy** has the privilege-escalation path described above (acceptable in the
  personal account; tighten it before any shared account).
- **Python versions:** 3.14.2 for local development, CI and Docker; 3.12 for the Lambda (RTM G-23).
- **Privacy:** holder names, adjusters, uploaders and access data never leave the MCP server, but
  other names in claim documents (witnesses, officers) and VINs still reach the model.
  Output-validation limits: [docs/output_validation_limitations.md](docs/output_validation_limitations.md).
- **Rate limiting:** none for `/token` or MCP (the SoW contract's 20 calls/s). Recommendations are
  limited by the daily quota.
- **Housekeeping:** `mcp_server/client.py` (an unused legacy client) and the standalone
  `run_*_workflow.py` scripts predate Milestone 4.
