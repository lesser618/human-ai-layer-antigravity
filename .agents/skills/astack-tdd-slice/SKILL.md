---
name: astack-tdd-slice
description: Enforces astack worktree isolation, failing-test-first TDD slicing, "Root cause: X because Y" bug-fix discipline, diff-cleaning unslop, and pre-PR gate counts.
origin_stack: astack
runtime: kepler+agy
---

# Skill: `astack-tdd-slice`

Disciplined vertical-slice implementation workflow for `personal-cognitive-os` in isolated Kepler worktrees.

## Trigger Conditions
- Implementing a new module, endpoint, CLI subcommand, or vertical feature slice.
- Diagnosing and fixing any test failure, regression, or runtime bug.
- Cleaning a feature branch diff and compiling pre-PR gate counts before review.

## Non-Trigger Conditions
- Documentation-only edits that do not change executable behavior or schemas.
- Direct edits on `main` (always isolate in a feature worktree first).

## Execution Protocol
1. **Worktree Isolation**: Create or enter an isolated Kepler worktree (`git worktree add .shadow/worktrees/<slug> -b feat/<slug>` or `python3 kepler_worktree_ctl.py`). Never mix unrelated changes in one branch.
2. **Failing-Test-First TDD Slicing**:
   - Write a focused, deterministic `unittest` test case for the slice first and observe it fail (`RED`) for the expected reason.
   - Implement the minimal Python 3.11+ stdlib change to make it pass (`GREEN`), wrapping all `sqlite3.connect(...)` calls in `contextlib.closing(...)` to prevent Windows `WinError 32` teardown locks.
   - Refactor cleanly while keeping tests green (`REFACTOR`).
3. **Mandatory Bug-Fix Root-Cause Rule**:
   - Before modifying production code for any bug fix, state explicitly: **`Root cause: X because Y`**, validated via `python3 dev_stack_gates.py --root-cause "Root cause: X because Y" --json`.
   - Add a regression test reproducing `X` that fails before the fix and passes after.
4. **Diff-Cleaning `unslop`**:
   - Run `python3 dev_stack_gates.py --slop-scan . --root . --json` and inspect `git diff` to remove dead code, debug prints, unused imports, speculative helpers, and unrelated formatting churn.
5. **Pre-PR Gate Counts (Attached as Evidence)**:
   Record exact counts in the staged PR summary:
   - `unittest` total passed / failed / skipped
   - `swarm_ctl.py check-stack --root .` violation count (`0` required)
   - `swarm_secret_scanner.py --scan-dir . --fail-on-findings --json` finding count (`0` / `CLEAN` required)
   - `dev_stack_gates.py --ship-check --root . --json` 4-state verdict (`PASS` required; `NOT_VERIFIED` never counts as `PASS`)

## Verification Gate
```bash
python3 dev_stack_gates.py --slop-scan . --root . --json
python3 -m unittest discover -v && python3 swarm_ctl.py check-stack --root .
```
