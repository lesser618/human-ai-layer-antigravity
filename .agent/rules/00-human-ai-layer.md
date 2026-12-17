---
trigger: always_on
description: Core Human-AI Abstraction Layer constitution, Windows ARM64 stdlib invariants, and 7-stack law for Google Antigravity.
---

# Antigravity Always-On Rule — `human-ai-layer`

Read and obey `AGENTS.md` (<=200-word compact budget) as the single source of truth.

1. **Mission:** Domain-agnostic Human-AI abstraction layer & multi-surface daemon on Windows ARM64. Never add hardcoded vertical demos (sports, math, CNC) to `src/human_ai_layer/`.
2. **Runtime Invariants:** Python 3.11+ stdlib only (`dependencies = []` in `pyproject.toml`), SQLite WAL with `contextlib.closing`, Ollama + Gemini + OpenAI-compatible Southbound `ModelRouter`.
3. **3-Tier Hard Context Firewall:** `FW-T1` local-safe code/redacted state; `FW-T2` redacted cloud egress; `FW-T3` `PrivacyTier.LOCAL_ONLY` (clipboard, secrets, private windows) strictly local (`ollama`), never cloud.
4. **7-Stack Law:**
   - **Graphify:** Read `graphify-out/GRAPH_REPORT.md` or run `python tools/devstack/graphify_repo_map.py --query <sym>` before raw grep.
   - **pstack + Worktrees:** 5-element prompt contracts; never edit directly on `main`.
   - **astack:** Failing test first in `tests/`, `Root cause: X because Y`, `dev_stack_unslop.py >= 80`.
   - **gstack / mstack:** Separate Tested vs. Unmeasured paths; grade with 4-state verdict via `python tools/devstack/ci_gate.py --strict`.
   - **SAFO + DoIA:** Map every task to `board.yaml` (`Refs #n` + `threat-model:`), respect `agents.yaml` pace, explicit `MODEL:`/`LOCAL-LLM:`/`spend:`, 2-round fix cap, no-push boundary.
