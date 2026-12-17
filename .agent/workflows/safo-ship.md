---
description: Prepare a SAFO + gstack ship-ready PR summary without pushing to remote.
---

# /safo-ship

1. Verify the task maps to an issue in `board.yaml` (`Refs #n` or `Closes #n`) and includes an AI-surface `threat-model:` line.
2. Check meter-aware routing compliance against `agents.yaml` and run `python tools/devstack/safo_board_router.py --demo --json`.
3. Run `/seven-stack-ci` and confirm 7/7 stages `PASS`.
4. Output a clean commit/PR summary with Tested vs. Unmeasured paths; do **not** push or merge to `main` without human approval (Tier 2 HITL).
