# Agent guidelines

- Use English for project code, documentation and workflow names. Use the user's language in customer conversations.
- Write source code, configuration and tests without comments or docstrings. Express intent through names, types and small functions.
- Maintain the README as the project harness. Use 🟢 DONE for verified behavior and 🟠 PENDING for outstanding work. Preserve the architecture, use case, integration and fixes sections and their identifiers.
- Keep test code, fixtures and runnable commands in the repository. Keep run results, transcripts, screenshots, coverage output, reasoning and justifications out of tracked files. Report execution details to the user.
- Use [update-readme-for-pr](.agents/skills/update-readme-for-pr/SKILL.md) for documentation changes and [review-payment-flow](.agents/skills/review-payment-flow/SKILL.md) for changes affecting money, identity, authorization or provider integration.
- The orchestrator assigns independent paths, shares the API contract, reviews cross-service boundaries and runs the combined checks. Use a reasoning model for ledger, authorization and concurrency work and an implementation model for bounded infrastructure or documentation tasks. Verify merged behavior before changing a status.
- Use synthetic accounts for development. Scope gateway calls to its linked account. The owner service records decisions on reviewed quotes and the connector submits the original provider reference. Require authenticated human approval before a debit. Preserve provider references across retries and reconcile uncertain outcomes.
- Treat Docker Compose on one Mac as the default deployment. Keep the public tunnel restricted to the exact WhatsApp webhook. Bind the owner UI and OAuth callback to Mac loopback. Keep local credentials in the ignored private environment file and keep the belo grant in connector memory.
- Verify both the app-level Meta callback and any test WABA override after changes to the Mac tunnel. Use the paired phone to verify text and voice replies.
- Keep agent tools and secrets scoped to their service. External deployments, provider enrollments and live financial operations require authorization for that action. Never place credentials, user recordings or live account data in the repository.
