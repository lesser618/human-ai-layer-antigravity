---
name: pstack-poteto-mode
description: Applies pstack (poteto-mode) engineering principles—foundational-thinking, redesign-from-first-principles, minimize-reader-load, unslop, benchmark-checklist, and show-me-your-work—adapted for local-first personal-cognitive-os development.
origin_stack: pstack
runtime: kepler+agy
---

# Skill: `pstack-poteto-mode`

Portable `poteto-mode` discipline for `personal-cognitive-os` (Python 3.11+ stdlib, SQLite WAL, localhost `127.0.0.1`, zero cloud dependencies). Goal: write less, sharper, empirically verified code with fearless parallel execution inside isolated worktrees.

## Trigger Conditions
- Designing or refactoring a module, MFSU schema, daemon, or workbench component.
- Reviewing an AI-generated diff for bloat, speculative abstractions, or low signal-to-noise ratio (`unslop`).
- Designing performance or correctness benchmarks (`benchmark-checklist`) before claiming improvements.

## Non-Trigger Conditions
- Pure read-only status lookups or one-line typo fixes that require no design or benchmark judgment.
- Tier 2 HITL governance actions (merges to `main`, permanent deletes, `AGENTS.md` or Thesis `T-01`–`T-05` mutations).

## Core Principles (Adapted for `personal-cognitive-os`)
1. **`foundational-thinking`**: State the invariant, data contract, and firewall tier (`FW-T1`, `FW-T2`, or `FW-T3` volatile-RAM airlock) before writing code. Never patch symptoms while leaving broken contracts intact.
2. **`redesign-from-first-principles`**: When a module accumulates layers of workarounds, step back and derive the minimal canonical SQLite WAL + stdlib design rather than stacking another adapter.
3. **`minimize-reader-load`**: Prefer flat control flow, explicit types, concise names, and small cohesive functions. Every line must earn its place; delete dead branches, redundant wrappers, and boilerplate docstrings that restate the function name.
4. **`unslop`**: Strip AI-generated fluff before staging a PR—remove unused imports, speculative config flags, over-abstracted base classes with one subclass, and defensive try/except blocks that swallow real errors.
5. **`benchmark-checklist`**: Before claiming a speedup, memory win, or accuracy gain, specify (a) deterministic seed/fixture, (b) baseline vs. candidate measurement via T-02 Python offload, (c) variance/tail latency (`p50`/`p95`), and (d) falsification criterion.
6. **`show-me-your-work`**: Never assert "tests pass" or "0 violations" from memory. Attach exact command outputs, exit codes, and gate counts to the staged PR receipt in `.shadow/staged_prs/`.

## Local-First & Safety Guardrails
- Enforce Python 3.11+ stdlib + SQLite WAL (`contextlib.closing(sqlite3.connect(...))` for Windows `WinError 32` safety).
- Zero external cloud tokens, zero external CDNs, zero `.shadow/vault.db` access.

## Verification Gate
Run deterministic verification and require an explicit `PASS` verdict (`NOT_VERIFIED` never counts as `PASS`):
```bash
python3 dev_stack_gates.py --slop-scan . --root . --json
python3 swarm_ctl.py check-stack --root .
```
