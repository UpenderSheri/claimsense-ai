# AI Claim Advisor hosting strategy (two phases)

**Status:** decided 2026-12-04 (Step 5.9). Phase 1 is in progress; Phase 2 is a
**future plan only**, not implemented.
**Audience:** the project owner and reviewers of the deployment.

## Phase 1: capstone submission and grading on ECS Express Mode

- It runs the **gated release image** `claimsense/agents:93cf175…`, pinned by
  digest `sha256:a097adf9…` (workflow #17).
- It meets the SoW architecture without deviation:
  - FastAPI container runtime;
  - secrets in SSM SecureString through an IAM role;
  - CloudWatch logs, dashboard and alarm (D7);
  - rollback to a previous gated image (D8).
- The MCP server stays on the existing AWS Lambda (contract 2.1), which keeps
  the audit trail in CloudWatch.
- It runs only for the grading window, at roughly $1.5–2 a day (one task plus
  the load balancer), and is deleted after the evidence is collected.

## Phase 2: long-term portfolio hosting (future, after grading)

**Target:** a Lightsail container service, Micro ($10 a month, 0.25 vCPU,
1 GB) or Small ($15 a month, 0.5 vCPU, 1 GB). The power is chosen from the
memory measured under load in Phase 1.

| Aspect | Plan |
|---|---|
| Image | The **same gated image**, pulled from private ECR through Lightsail's image-puller role (no access keys). Referenced by its immutable tag |
| MCP | Unchanged: the existing Lambda |
| HTTPS and domain | Managed HTTPS. Custom domain through a Lightsail certificate. Check the domain price first (`.ai` is typically ~$70–100 a year) |
| Secrets | Lightsail deployment environment variables (no SSM integration). **Deviation** from the SoW, to document |
| Monitoring | Lightsail CPU and memory metrics (no alerting). D7 alarms and dashboard stay on the MCP Lambda in CloudWatch. **Deviation** for the API logs |
| Rollback | Lightsail keeps the last 50 deployment versions |
| Controls | Authentication, RBAC, PDF restrictions and quotas are unchanged (one node, so the in-memory quota stays valid) |
| Public sharing | Only after the guest design (`docs/guest_access_design.md`): no instructor documents for guests |

**Rejected alternatives:**
- A **Lightsail instance** ($12, 2 GB): no IAM roles, so it needs a
  long-lived access key, plus self-managed TLS and patching.
- **Lambda for the API** (~$1–3 a month): needs image and code changes and a
  paid re-gate.
