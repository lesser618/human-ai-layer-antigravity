---
description: Run the full 7-stack CI verification gate (mstack, astack, Graphify, Kepler/Antigravity lint, DoIA, SAFO, privacy hygiene).
---

# /seven-stack-ci

1. Run the unified 7-stack CI gate in strict mode:
   ```powershell
   python tools/devstack/ci_gate.py --root . --strict --json
   ```
2. Report the deterministic **mstack** 4-state verdict (`PASS`, `FAIL`, `NOT_VERIFIED`, or `BLOCKED`) and list **Tested** vs. **Unmeasured** paths (**gstack**).
3. Do not declare completion unless all 7 stages exit `0` and `dev_stack_unslop.py` stays >= 80.
