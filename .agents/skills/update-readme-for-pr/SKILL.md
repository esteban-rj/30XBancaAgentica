---
name: update-readme-for-pr
description: Update the engineering harness in docs/ARCHITECTURE.md and the business-facing README when a pull request changes Ana de Belo.
---

# Update the README for a pull request

1. Read the root AGENTS.md, docs/ARCHITECTURE.md, README.md and the actual branch diff, including intended new files. Trace each affected entry point to its implementation.
2. Preserve the UC and IT identifiers. Update the diagram, affected flow, Hermes operating contract and corresponding status in docs/ARCHITECTURE.md. Keep README.md focused on customer capabilities, illustrative media and launch instructions. Distinguish local simulation, configured adapters, cloud resources and live operations.
3. Run integration checks only in disposable staging, with synthetic credentials and isolated volumes. Mark an item 🟢 DONE only for behavior verified at that boundary. Mark planned, partial or unverified behavior 🟠 PENDING. Split an item when its local and live states differ.
4. Write English descriptions of completed or pending work. Record commands users need to operate the project. Keep test results, run links, logs and implementation justifications out of the repository.
5. Check relative links, rendered diagram syntax, labels and git diff whitespace. Report verification to the user in chat.
