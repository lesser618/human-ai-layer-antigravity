# AGENTS.md — `human-ai-layer` (<=200-word compact budget)

Domain-agnostic Human-AI abstraction layer & multi-surface daemon for **Windows ARM64** (Python 3.11+ stdlib, `dependencies = []`, SQLite WAL + `contextlib.closing`, Ollama + Gemini + OpenAI-compat). Never add hardcoded domain demos to core.

## 3-Tier Autonomy
- **Tier 0** (Read-Only): `doctor`, `models`, Graphify queries (`graphify-out/GRAPH_REPORT.md` before raw grep).
- **Tier 1** (Reversible Local): isolated Kepler worktree edits (`tools/devstack/kepler_worktree_ctl.py`), TDD tests, `python tools/devstack/ci_gate.py --strict`.
- **Tier 2** (HITL): `main` merges, remote pushes, `pyproject.toml` dependency changes, or firewall policy edits.

## 3-Tier Hard Context Firewall
- **FW-T1** (Local-Safe): redacted ambient state, code, tests, `graphify-out/`.
- **FW-T2** (Redacted Egress): sanitized prompts to cloud drivers (`gemini`, `openai_compat`).
- **FW-T3** (Vault/Local-Only): `PrivacyTier.LOCAL_ONLY` (clipboard, secrets, private windows) — strictly local (`ollama`), never cloud.

## 7-Stack Law
Follow `.agents/skills/` (`pstack`, `gstack`, `mstack`, `astack`, `graphify`, `safo`, `doia`): 5-element prompt contracts, failing tests first, `unslop >= 80`, `board.yaml` (`Refs #n` + `threat-model:`), explicit `MODEL:`/`LOCAL-LLM:`/`spend:` briefs, 2-round fix cap, and `ci_gate.py --strict` before handoff.
