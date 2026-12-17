---
name: safo-no-hidden-work
description: Encodes ChiefGyk3D/scrum-around-and-find-out (SAFO) No-Hidden-Work enforcement, measurement-backed agent routing, board-as-code discipline, and guard-hook verification.
---
# SAFO — Scrum Around and Find Out

Source: `ChiefGyk3D/scrum-around-and-find-out` ("no hidden work").

## Core Rules
1. **No Hidden Work:** Every unit of work (human or agent) must have a tracked task/issue/card ID before execution starts, and every staged PR or commit must link its ID (`Refs #<id>` or `Closes #<id>`). Work without a tracked card is a process defect.
2. **Measurement-Backed Routing (`swarm_quota_governor.py`):** Route tasks by empirically measured task shape and live quota headroom (`GREEN < 60%`, `YELLOW 60-75%`, `RED >= 75%`):
   - Zero-cost text triage, summaries, and log digests -> local Ollama (`127.0.0.1:11434`) first, verified by a frontier model before applying.
   - Mechanical code from a complete spec -> fast tier (`flash`).
   - Code from prose, task reviews, and ops runbooks -> default reasoning tier (`pro`).
   - Security-sensitive or risky changes -> `implementer` builds it, independent `adversarial_reviewer` attacks it before merge.
3. **Guard Hooks & Evidence-Verified Profiles:** Pre-dispatch guards check that every subagent brief names an explicit known model, an approval token for escalation tiers, and a valid task ID. Claims about agent performance must point to measured outcomes (`outcomes` / `dev_stack_retro.py`), never vibes.
4. **Read-Only Protection & Doctor Checks:** Verify branch protection / Tier 2 HITL merge gates and run `os_doctor.py --strict --json` + `dev_stack_ci_runner.py --root . --json` as read-only health checks before shipping.
