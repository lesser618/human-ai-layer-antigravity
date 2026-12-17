---
name: mstack-verify-gate
description: Enforces mstack script-backed 4-state verdicts (PASS | FAIL | NOT_VERIFIED | BLOCKED where NOT_VERIFIED never counts as PASS), Tier-1-safe deletion, and structured session handoffs.
origin_stack: mstack
runtime: kepler+agy
---

# Skill: `mstack-verify-gate`

Deterministic verification, safe-delete, and session handoff protocol for `personal-cognitive-os`.

## Trigger Conditions
- Closing any task, build wave, bug fix, or staged PR that requires an authoritative completion verdict.
- Removing obsolete files, records, or artifacts (`safe-delete`).
- Ending a work session or handing off state between Kepler worktrees, subagents, or `agy` CLI sessions (`handoff`).

## Non-Trigger Conditions
- Exploratory brainstorming where no files, schemas, or state are modified and no completion verdict is claimed.
- Permanent deletion without Tier 2 HITL approval (forbidden; use `safe-delete` tombstoning instead).

## Script-Backed 4-State Verdict Rule
Every engineering claim MUST terminate in exactly one script-backed state emitted by `dev_stack_gates.py`:
- **`PASS`**: Deterministic verification script executed cleanly, exited `0`, and all assertions/invariants succeeded.
- **`FAIL`**: Verification script executed and detected one or more failing tests, stack violations, secret findings, or invariant breaches. Must be fixed before staging.
- **`NOT_VERIFIED`**: Verification script was not run, was skipped, or lacked coverage for the changed scope. **Hard Rule: `NOT_VERIFIED` NEVER counts as `PASS`.** Never report a task complete while any required check is `NOT_VERIFIED`.
- **`BLOCKED`**: Execution could not proceed due to a missing dependency, Tier 2 HITL gate, active `PIN_HITL_SWITCH` lock, or external conflict. Report the exact blocker and stop cleanly.

## `safe-delete` Protocol
1. Never permanently delete repository files or SQLite rows directly under Tier 1 autonomy.
2. Generate a reversible deletion plan with `python3 dev_stack_gates.py --safe-delete <path...> --root . --json`.
3. Tombstone retired SQLite rows into `.shadow/archive.db` (30-day restore window) and record a rollback manifest. Permanent deletion of tracked assets or archives requires Tier 2 HITL approval.

## Session `handoff` Protocol
Emit a concise, firewall-safe (`FW-T1` only; zero `FW-T3` payloads) handoff envelope containing:
1. Exact files created/modified and active branch/worktree path.
2. Script-backed 4-state verdict receipt (`PASS | FAIL | NOT_VERIFIED | BLOCKED`) with exact command outputs.
3. Open blockers, pending Tier 2 HITL approvals, and the exact next-session resume command.

## Verification Gate
```bash
python3 dev_stack_gates.py --demo --root . --json
python3 swarm_secret_scanner.py --scan-dir . --fail-on-findings --json
```
