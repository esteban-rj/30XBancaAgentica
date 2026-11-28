---
name: update-readme-for-pr
description: Maintain the banking README architecture, use case flows, integration scenarios and fixes when a pull request changes project behavior or status.
---

# Update the README for a pull request

1. Read the root AGENTS.md, README.md and the actual branch diff, including intended new files. Trace each affected entry point to its implementation.
2. Preserve the UC and IT identifiers. Update the architecture diagram, affected flow and corresponding status together. Distinguish local simulation, configured adapters, cloud resources and live operations.
3. Run the affected checks outside tracked output paths. Mark an item 🟢 DONE only for behavior verified at that boundary. Mark planned, partial or unverified behavior 🟠 PENDING. Split an item when its local and live states differ.
4. Write English descriptions of completed or pending work. Record commands users need to operate the project. Keep test results, run links, logs and implementation justifications out of the repository.
5. Check relative links, rendered diagram syntax, labels and git diff whitespace. Report verification to the user in chat.
