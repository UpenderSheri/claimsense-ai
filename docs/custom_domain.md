# Custom domain for AI Claim Advisor: options (documented, not configured)

**Status:** planning note (Step 5.9). No domain has been purchased and no DNS
or certificate is configured.
**Audience:** the project owner choosing a shareable HTTPS address.

ECS Express Mode gives the service an AWS-generated HTTPS URL. A custom name
such as `aiclaimadvisor.com` or `claims.<your-domain>` needs three things:

1. **A domain.** Register it in Route 53 or any registrar. A `.com` typically
   costs about $13–15 a year, depending on the TLD; check the registrar's
   price.
2. **A TLS certificate.** AWS Certificate Manager (ACM) issues public
   certificates free of charge, validated through a DNS record. It must be in
   `us-east-1` for CloudFront, or in the load balancer's region for an ALB.
3. **Routing**, one of:
   - **A. DNS alias to the Express Mode load balancer, plus the certificate on
     its HTTPS listener.** No extra service. Express Mode manages the load
     balancer and its listener rules, so first check that it supports a
     custom domain or extra certificate without being overwritten on the next
     deployment.
   - **B. CloudFront in front of the service URL, with the custom domain and
     the ACM certificate.** It leaves the Express Mode resources untouched.
     Small extra cost at demo traffic; it can also add caching and AWS WAF.

   Route 53 hosted zone: about $0.50 a month, plus negligible queries.

## Before sharing the link publicly (LinkedIn, friends)

- **Who can sign in.** Only the five evaluator accounts exist. Public visitors
  need the deferred guest design (`docs/guest_access_design.md`): separate
  accounts, an allowlist of claims, **no instructor PDFs**, and a low quota.
  Do not share evaluator passwords.
- **Course materials.** IK confirmed in writing (2026-12-10, ADR-034) that the
  instructor-provided synthetic data may be published with the repository.
  Public visitors still get no application access without the guest design.
- **Cost.**
  - The per-user daily quota limits model spend per account.
  - OpenAI budget alerts are notifications, not hard caps.
  - The hosting runs all the time (see the Step 5.9 cost estimate), so stop or
    delete the service when the demo period ends.
- **Abuse.** Optional AWS WAF rate-based rules on CloudFront or the ALB add
  about $5 a month or more, plus per-request charges.

## Recommended path

Deploy with the AWS-generated HTTPS URL first: it is enough for evaluators.
Add the custom domain only when guest access exists, preferably through
option B, which leaves the managed Express Mode resources unchanged.
