---
description: Execute an astack + pstack TDD feature or bugfix slice inside an isolated worktree.
---

# /tdd-slice

1. Confirm the SAFO issue ID in `board.yaml` and its `threat-model:` line.
2. Run `/graphify-first` to map callers and blast radius.
3. Restate the **pstack** 5-element contract (Goal, Context, Constraints, Acceptance, Verification) in your own words.
4. Write a failing test in `tests/` first; for bugfixes, state `Root cause: X because Y`.
5. Implement the minimal stdlib-only fix in `src/human_ai_layer/`.
6. Run `python tools/devstack/dev_stack_unslop.py --scan src/human_ai_layer --min-score 80 --strict` and `/seven-stack-ci`.
