# Enhancement backlog (Step 11.5)

**Status:** scheduled as **Step 11.5**: after the incident drill (Step 11),
before final submission (Step 12). Not implemented yet. Items 1–5 change the
application, so they need offline tests, one gated CI release (about $0.17;
the newly gated image is then deployed by digest), a redeploy of the ECS
service, and re-verification of the custom-domain rule and the A2 alarm's
target groups after the update.
**Audience:** the project owner, after grading.

| # | Enhancement | Notes |
|---|---|---|
| 1 | Raise the daily recommendation quota from 25 to 100 per user | Deployment setting `CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA`; check the OpenAI key's monthly limit and the budget alerts first |
| 2 | Hide recommendation usage from regular users | Console shows "Recommendations used today" only to administrators; the API's `/me` fields are adjusted accordingly |
| 3 | Administrator-only settings screen to manage the quota | Needs an administrator role (not one of the four CMS groups), RBAC-protected endpoints, audit of changes and persistent storage (the quota is in memory today) |
| 4 | Loading spinner when selecting a claim | Claim details load through MCP and can take a moment |
| 5 | Investigate slow claim loading | Measure the MCP round trips (one Lambda session per request, cold starts); consider reusing sessions or caching read-only metadata |

Also recorded for later: the `docs/guest_access_design.md` guest accounts,
moving to Lightsail (`docs/hosting_strategy.md`), HSTS and an HTTP→HTTPS
redirect, and upgrading the GitHub Actions to their Node 24 versions.
