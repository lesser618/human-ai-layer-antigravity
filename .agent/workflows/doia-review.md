---
description: Run a Department of Internal Arguments (DoIA v0.4.0) adversarial second-agent review.
---

# /doia-review

1. Adopt `.agents/agents/qc-auditor.md` (no-push boundary, 2-round fix cap).
2. Verify explicit `MODEL:`, `LOCAL-LLM:`, `spend:`, `Refs #n`, and `threat-model:` headers.
3. Run `python tools/devstack/doia_brief_validator.py --demo --json` and `/seven-stack-ci`.
4. Classify every finding strictly as `blocking`, `important`, or `minor`, and emit a final **mstack** 4-state verdict (`PASS`, `FAIL`, `NOT_VERIFIED`, `BLOCKED`) with **Tested** vs. **Unmeasured** paths (**gstack**).
