# claimsense-ai

ClaimSense AI — Multi-agent claims adjudication copilot with deterministic controls, evidence-grounded reasoning, and human confirmation.

ClaimSense drafts a first-decision **recommendation** for auto physical-damage
claims. A licensed adjuster confirms every outcome; the system never approves,
denies or pays a claim (ADR-003). Built for the Interview Kickstart FDE
capstone (client scenario: AutoSure Insurance, synthetic data only).

## Status (Milestone 4)

| Area | Status |
|---|---|
| Milestone 3 workflow (4 OpenAI agents, RAG, deterministic checks) | Working, unchanged behaviour |
| FastAPI API with JWT (OAuth2 Bearer) authentication | Done |
| Role + per-claim RBAC before any MCP/RAG/agent call | Done (100-case RBAC matrix) |
| JWT verified again **inside** the MCP server; one audit record per MCP call | Done |
| MCP over stdio (default) and over MCP Streamable HTTP | Done |
| MCP server on **AWS Lambda** (SoW D5) | Deployed and validated (see [AWS deployment](#aws-lambda-deployment)) |
| SoW **AC-5** (Alice 403, Bob 200) and **AC-6** (every MCP call audited) | PASS locally and against the deployed Lambda |
| Automated tests | **594 passed** (OpenAI blocked) |
| Evaluation suite / CI eval gate (ADR-007), dashboards (W5) | Not done - see [Known gaps](#known-gaps-and-limitations) |

## Architecture

Only the **MCP integration server** runs in AWS. The API, the Milestone 3
workflow, the agents and RAG run in the development environment (GitHub
Codespaces) and call MCP over HTTPS.

```mermaid
flowchart LR
  subgraph CS["GitHub Codespaces (development host)"]
    USER["Adjuster / curl / CLI"]
    API["FastAPI API<br/>api/main.py<br/>JWT check → RBAC → workflow"]
    WF["Milestone 3 workflow<br/>run_claim_workflow()"]
    AG["4 agents<br/>OpenAI Agents SDK"]
    RAG["RAG<br/>ChromaDB (chroma_db/)"]
    MC["MCP client<br/>mcp_client/client.py"]
    MSL["Local MCP server<br/>mcp_server/server.py (stdio)"]
    LOG["Audit logs<br/>logs/access_audit.jsonl"]
    USER -->|"POST /token, then Bearer JWT"| API
    API --> WF
    API --> LOG
    WF --> AG
    WF --> RAG
    WF --> MC
    MC -.->|"default: stdio<br/>JWT in MCP request meta"| MSL
  end

  subgraph AWS["AWS account · us-east-1"]
    URL["Lambda Function URL<br/>AuthType NONE<br/>reserved concurrency 2"]
    LWA["AWS Lambda Web Adapter layer"]
    MSH["MCP server, Streamable HTTP<br/>mcp_server/http_app.py<br/>JWT verify → claim RBAC → data"]
    SSM[("SSM SecureString<br/>JWT signing secret")]
    CW[("CloudWatch Logs<br/>audit records, 90 days")]
    DATA[("Bundled synthetic data<br/>claims JSON + claim PDFs")]
    URL --> LWA --> MSH
    MSH -->|"read at cold start"| SSM
    MSH -->|"stdout JSON lines"| CW
    MSH --> DATA
  end

  MC ==>|"CLAIMSENSE_MCP_URL set:<br/>HTTPS + Authorization: Bearer user JWT"| URL
  AG -.-> OAI[("OpenAI API")]
  RAG -.-> OAI
```

Trust boundaries (ADR-002, ADR-009 … ADR-014):

1. **API**: verifies the JWT, then the user's role and the instructor's
   per-claim access decision. Denied requests never reach MCP, RAG or agents.
2. **MCP server**: verifies the *same user's* JWT again and re-checks claim
   access for every tool call (defense in depth); writes the audit record.
3. **Models** receive claim facts only: no requester identity, no holder
   names, no access map (ADR-012).
4. **Adjuster**: confirms every recommendation (ADR-003).

### Repository layout

| Path | Purpose |
|---|---|
| `api/main.py` | FastAPI app: `/health`, `/token`, `/claims/{claim_id}/recommendation` |
| `services/auth.py` | Argon2 password check, JWT issue/verify (HS256) |
| `services/rbac.py` | Role permissions + per-claim access from the instructor data |
| `services/access_audit.py`, `services/request_log.py` | Structured audit records and request metrics |
| `services/model_input.py` | Removes sensitive fields from AI model inputs |
| `services/request_context.py` | Per-request user, request ID and JWT (never logged) |
| `claimsense_agents/` | Milestone 3 workflow and agents |
| `mcp_server/server.py`, `access.py` | MCP tools + JWT/RBAC/audit for every call (stdio) |
| `mcp_server/http_app.py`, `lambda_secrets.py` | Same server over HTTP; SSM secret loader (Lambda) |
| `mcp_client/` | MCP client (stdio or HTTP) and smoke test |
| `scripts/` | Credentials, token, log scan, Lambda build |
| `aws/` | Deploy + evidence scripts, targets, IAM policy, [DEPLOYMENT.md](aws/DEPLOYMENT.md) |
| `retrieval/` | RAG ingest and search |
| `tests/` | 594 tests (unit, API, MCP, HTTP, packaging, AWS scripts with a fake AWS CLI) |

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

**Claim PDFs.** The instructor's claim documents come from the session pack and
are not committed. Place them at
`data/instructor/session_pack/synthetic_documents/claims/<CLAIM_ID>/*.pdf`.
Without them, the document tool returns no documents and the workflow returns
the deterministic `NEEDS_REVIEW` ("documents missing"); the Lambda build
requires them.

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
python -m claimsense_agents.run_claim_workflow CLM-2024-2019        # Milestone 3 workflow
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

The image contains the code, the instructor data and PDFs, and (if built
locally) the RAG index, but **no secrets**: `.env`, `secrets/`, `logs/`,
`build/`, `aws/evidence/`, personal AWS target settings, host bytecode and
macOS metadata are excluded by `.dockerignore`. Containers use the **generic**
`CLAIMSENSE_JWT_SECRET` (see "Two kinds of JWT secret" above), passed at run time. Its default command is the
MCP smoke test; CI builds it on every push.

```bash
docker build -t claimsense-ai .
set -a; . ./.env; set +a                                   # secret from your .env, not the image
export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)
docker run --rm -e CLAIMSENSE_JWT_SECRET -e CLAIMSENSE_ACCESS_TOKEN claimsense-ai

# API in a container (demo password hashes mounted read-only):
docker run --rm -p 8000:8000 --env-file .env -v "$PWD/secrets:/app/secrets:ro" \
  claimsense-ai uvicorn api.main:app --host 0.0.0.0 --port 8000
```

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
The API maps MCP `UNAUTHENTICATED`/`FORBIDDEN` to 401/403.

## Audit logging and observability

| Log | Content |
|---|---|
| `logs/access_audit.jsonl` (or CloudWatch on Lambda) | One JSON line per login, token failure, authorization decision, workflow run and **MCP call**: `timestamp, request_id, user_id, user_group, tool, resource_id, result (allowed/denied/error), reason, contract_version`, plus `event`, `action`, `reason_code`, `duration_ms` |
| stdout, logger `claimsense.request` | One line per HTTP request: `request_id, method, path, status, duration_ms` (error rate and latency) |
| `logs/claim_audit.jsonl` | Milestone 3 decision log |

Never logged: passwords, JWTs, the JWT secret, query strings, request bodies,
claim contents. `python scripts/scan_logs.py [files…]` checks logs for holder
names, VINs, claim text, JWTs, Argon2 hashes, API keys and known secrets
(read-only; never prints the values).

## Testing

```bash
OPENAI_API_KEY=test-key-not-real OPENAI_BASE_URL=http://127.0.0.1:9 python -m pytest tests/ -q
```

**594 passed** (GitHub Codespaces, Python 3.14). Tests create their own
temporary JWT secrets, credentials and audit files; agents and RAG are mocked;
the OpenAI variables above make any unmocked call fail locally. Coverage
includes: 401 cases (missing, expired, forged, `alg: none`, wrong issuer),
AC-5, AC-6, the 100-case RBAC matrix through the API and 200 calls inside MCP,
JWT forwarding and concurrency isolation, MCP over real HTTP, model-input
redaction, audit fields, log scanning, Lambda packaging, the SSM loader, and
the AWS scripts against a fake AWS CLI.

## AWS Lambda deployment

Full guide: **[aws/DEPLOYMENT.md](aws/DEPLOYMENT.md)** (sign-in, targets,
permissions, rollback, cleanup).

```bash
python scripts/build_mcp_lambda.py --smoke-python /usr/bin/python3.12   # ZIP: 33.5 MB zipped, 86.8 MB unzipped
python aws/deploy_mcp_lambda.py --target personal                        # plan only, no AWS calls
python aws/deploy_mcp_lambda.py --target personal --apply                # deploy (type the account's last 4 digits)
python aws/collect_evidence.py --target personal --ac5-ac6               # AC-5 / AC-6 evidence
```

- **What runs in AWS**: the MCP server only, as a ZIP Lambda (Python 3.12,
  x86_64, 512 MB, 30 s) with the AWS Lambda Web Adapter layer, a Function URL,
  the JWT secret in SSM SecureString, an execution role limited to its logs
  and that one parameter, and a CloudWatch log group with 90-day retention.
- **Targets**: `--target personal` / `--target ik` select the AWS CLI profile,
  region, the target's own JWT secret and demo logins. The same ZIP and code
  deploy to any account. Every deploy shows the signed-in account (masked),
  refuses root and any account other than the pinned one, and needs the
  account's last 4 digits.

### Deployment result (24 November 2026)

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

- **Reserved concurrency 2 is mandatory**: the deploy sets it, reads it back,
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
| `OPENAI_API_KEY` | agents, RAG | OpenAI access (`OPENAI_MODEL` is not read; agents use `gpt-4o-mini`) |
| `CLAIMSENSE_JWT_SECRET` | API, MCP, CLI, Docker | Generic HS256 signing secret for local use, ≥ 32 bytes |
| `CLAIMSENSE_CREDENTIALS_FILE` | login | Demo password hashes (default `secrets/demo_credentials.json`) |
| `CLAIMSENSE_ACCESS_TOKEN` | CLI, smoke test | A real user's JWT (`scripts/get_token.py`) |
| `CLAIMSENSE_MCP_URL` | MCP client | Use HTTP instead of stdio |
| `CLAIMSENSE_MCP_ALLOWED_HOSTS` | HTTP MCP server | Accepted Host headers (default `127.0.0.1:*,localhost:*`) |
| `CLAIMSENSE_ACCESS_AUDIT_FILE` / `_SINK` | audit | File path / `file` or `stdout` |
| `CLAIMSENSE_JWT_SECRET_SSM_PARAM` | Lambda | SSM parameter name holding the secret |
| `CLAIMSENSE_JWT_SECRET_<TARGET>` | deploy and evidence scripts only | Each AWS target's own secret (e.g. `_PERSONAL`, `_IK`); not used locally |

## Known gaps and limitations

- **Deployer IAM policy** has the privilege-escalation path described above
  (must be tightened before the IK account).
- **Only the MCP layer is in AWS.** The API, workflow, agents and RAG run in
  Codespaces; ADR-008's Bedrock AgentCore target is not implemented (ADR-013).
- **Evaluation suite**: `evals/eval_cases.json` has 1 case; ADR-007's 20 → 150
  cases and the CI eval gate are not implemented (W3/W5 scope).
- **CI** has not yet run on the Milestone 4 changes (tests pass locally on
  Python 3.14; CI uses 3.11). The Docker commands above were not re-run during
  Milestone 4.
- **Observability W5 items**: no CloudWatch dashboard, alarm or incident drill yet.
- **Privacy**: model inputs drop holder names, adjusters and access data, but
  other names in claim documents (witnesses, officers) and VINs still reach the
  model; adjuster names inside document text are not redacted.
- **Rate limiting**: none for `/token` or MCP (the SoW contract's 20 calls/s).
- **Operations**: `aws login` sessions expire (sign in again and re-run; every
  deploy step is safe to repeat); the adapter layer version is pinned to 30;
  `opentelemetry-api` is not pinned in the Lambda build.
- **Housekeeping**: one Milestone 3 test writes a line to
  `logs/claim_audit.jsonl`; `mcp_server/client.py` (unused legacy client) and
  the standalone `run_*_workflow.py` scripts predate the Milestone 4 changes.
