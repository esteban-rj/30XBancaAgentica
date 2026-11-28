---
name: update-readme-for-pr
description: Update the 30X Agentic Banking README harness from a pull request's diff and test evidence. Use when preparing a PR or bringing its architecture, use case flows, integration scenarios or fixes up to date.
---

# Update the README for a pull request

1. Read the current root `README.md` and the changes in the PR. For an existing PR, use its actual base branch and head commit. For a PR in preparation, include the local staged and unstaged changes and any new files intended for it. Work on the PR's branch or worktree so the README edit belongs to the same change.
2. Match observable behavior to the affected README section. Update the Mermaid architecture when a boundary or responsibility changes. Update the relevant use case flow when a user action, approval, failure path or provider capability changes. Preserve existing UC and IT identifiers so links and test history stay usable.
3. For each affected integration scenario, inspect or run the relevant check. Record the fixture or command, expected outcome and actual evidence. Use **🟠 PENDING** for planned, unrun or failing checks and **🟢 DONE** for verified results. Identify whether evidence comes from a simulator, a live read-only integration or provider documentation. A simulator pass proves the simulated path. Only mark a live path complete when corresponding live evidence exists.
4. In **Fixes**, record the observed symptom, affected UC or IT, correction and regression result. Keep documentation corrections explicitly labeled. Link to relevant test code, a sanitized check run or an applicable primary source. Keep account details, approval links and tokens out of the public README.
5. Keep project prose in English. Confirm the architecture, diagrams, demo amounts, table statuses and navigation agree after the edit. Check the edited Markdown with `git diff --check` (and `git diff --cached --check` for staged changes). Parse or preview changed Mermaid diagrams where a renderer is available.
6. Summarize the affected flows, checks run and any remaining pending items in the PR description or handoff. If the diff and the available evidence do not change the harness, report that finding without making a cosmetic edit.
