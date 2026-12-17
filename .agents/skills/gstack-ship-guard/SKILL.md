---
name: gstack-ship-guard
description: Enforces gstack specialist sprint stages (/office-hours -> /plan-eng-review -> /review -> /qa -> /gstack-ship), /careful and /guard destructive-command blocking, and PR evidence receipts via dev_stack_gates.py.
origin_stack: gstack
runtime: kepler+agy
---

# Skill: `gstack-ship-guard`

Role-structured sprint pipeline and safety guardrails for `personal-cognitive-os` under GitKraken Kepler and Antigravity `agy` CLI.

## Trigger Conditions
- Running a multi-step feature build, architectural change, or release wave from scoping through staged PR delivery.
- Executing shell commands, file mutations, or git operations that could be destructive or cross firewall/autonomy boundaries (`/careful`, `/guard`).
- Preparing a staged PR evidence receipt in `.shadow/staged_prs/` (`/gstack-ship`).

## Non-Trigger Conditions
- Quick read-only code inspection or single-question research queries with no filesystem or git mutations.
- Bypassing Lucas's Tier 2 HITL approval or physical `PIN_HITL_SWITCH` hardware lock (strictly forbidden).

## Specialist Sprint Stages
1. **`/office-hours` (Scope & Problem Framing)**: Clarify the user problem, firewall tier (`FW-T1`/`FW-T2`/`FW-T3`), autonomy tier, and falsifiable success criteria before writing code.
2. **`/plan-eng-review` (Architecture & Contract Lock)**: Lock module boundaries, SQLite WAL schema/migration rollback plan, `contextlib.closing` lifecycle, and exclusive file ownership across parallel agents.
3. **`/review` (Adversarial Code & Diff Review)**: Inspect staged diffs for regressions, firewall leaks, unclosed SQLite handles, and slop; reserve 15–20% of review output for counter-evidence and edge cases.
4. **`/qa` (Deterministic Verification)**: Run full `unittest` discovery, `swarm_ctl.py check-stack --root .`, `swarm_secret_scanner.py --scan-dir . --fail-on-findings --json`, and `dev_stack_gates.py` checks.
5. **`/gstack-ship` (Evidence-Backed PR Staging)**: Emit a structured PR evidence receipt into `.shadow/staged_prs/` containing exact test counts, stack violations (`0`), secret findings (`0`), rollback manifest, and 4-state gate verdict. Stop at Tier 2 HITL gate for Lucas's merge approval.

## `/careful` & `/guard` Destructive-Command Blocking
Before executing any shell or git mutation, validate it with `--guard-cmd` and block or escalate to Tier 2 HITL for:
- Recursive or forced deletion (`rm -rf`, `del /s /q`, `shutil.rmtree` outside disposable temp dirs).
- Destructive git history or working-tree operations (`git reset --hard`, `git push --force`, `git clean -fdx`, direct commits/merges to `main`).
- Destructive SQLite DDL (`DROP TABLE`, `TRUNCATE`, unlogged bulk `DELETE` without `.shadow/archive.db` tombstoning).
- Any read/write/export touching `.shadow/vault.db` (`FW-T3`) or introducing cloud tokens/CDNs.

## Verification Gate
```bash
python3 dev_stack_gates.py --guard-cmd "<command-or-patch>" --root . --json
python3 dev_stack_gates.py --ship-check --root . --json
```
