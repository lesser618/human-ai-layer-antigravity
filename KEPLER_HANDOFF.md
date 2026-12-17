# Kepler Handoff Kit — `human-ai-layer` (Windows ARM64 + Full 7-Stack)

Everything required to unpack, verify, open in **GitKraken Kepler** (or Antigravity, Cursor, Windsurf, VS Code, Claude Code), and dispatch your first isolated multi-agent wave immediately.

---

## 1. Unpack & Initialize Git (Windows ARM64 PowerShell)

```powershell
Expand-Archive -Path .\human_ai_layer_v0_1_kepler_7stack.zip -DestinationPath .
cd .\human-ai-layer
git init -b main
git add .
git commit -m "chore: bootstrap human-ai-layer v0.1.0 with Windows ARM64 daemon and 7-stack harness"
```

## 2. Bootstrap Python & Verify All 7 Stacks

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_win_arm64.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\kepler_verify.ps1
```

Edit `.env` to add `GEMINI_API_KEY` (optional) and verify `OLLAMA_HOST=http://127.0.0.1:11434`. Start the local daemon anytime with:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_daemon.ps1
```

---

## 3. Integrated 7-Repo Developer Stack Map

| Stack | Repo Integration in `human-ai-layer` | Command |
| :--- | :--- | :--- |
| **mstack** | 4-state verdicts (`PASS`/`FAIL`/`NOT_VERIFIED`/`BLOCKED`), `.agents/skills/mstack-verify-gate/` | `python tools/devstack/ci_gate.py --strict` |
| **gstack** | Sprint flow (`/office-hours` → `/plan-eng-review` → `/review` → `/qa` → `/gstack-ship`), `.agents/skills/gstack-ship-guard/` | `python tools/devstack/dev_stack_gates.py --demo` |
| **pstack** | 5-element prompt contract + Kepler isolated worktrees, `.agents/skills/pstack-poteto-mode/` | `python tools/devstack/kepler_worktree_ctl.py --root . lint` |
| **astack** | TDD failing-test-first slices + AST unslop & complexity gate, `.agents/skills/astack-tdd-slice/` | `python tools/devstack/dev_stack_unslop.py --scan src/human_ai_layer --strict` |
| **Graphify** | Local AST/semantic repo graph (`graphify-out/{graph.json,GRAPH_REPORT.md,graph.html}`), `.agents/skills/graphify-knowledge-graph/` | `python tools/devstack/graphify_repo_map.py --root . --out-dir graphify-out` |
| **SAFO** | No-hidden-work `board.yaml`, meter-aware `agents.yaml`, `Refs #n` + `threat-model:`, `.agents/skills/safo-no-hidden-work/` | `python tools/devstack/safo_board_router.py --demo` |
| **DoIA** | 13 process roles vs packs, `MODEL:`/`LOCAL-LLM:`/`spend:` headers, 2-round fix cap, no-push boundary, `.agents/skills/doia-internal-arguments/` | `python tools/devstack/doia_brief_validator.py --demo` |

*Optional upstream Graphify CLI:* `uv tool install graphifyy && graphify install` (the built-in stdlib `graphify_repo_map.py` works out of the box with zero installs).

---

## 4. Opening in GitKraken Kepler & Dispatching Wave 1

1. Open the `human-ai-layer` folder in **GitKraken Kepler**.
2. Kepler automatically reads **`AGENTS.md`**, **`.agents/agents/*.md`**, **`.agents/skills/`**, **`board.yaml`**, **`agents.yaml`**, and **`graphify-out/GRAPH_REPORT.md`**.
3. Create an isolated worktree per SAFO issue (never edit directly on `main`):
   ```powershell
   git worktree add .shadow\worktrees\issue-2-local-compactor -b feat/issue-2-local-compactor
   ```
4. Paste the **Kepler Kickoff Prompt** below into your Kepler builder session:

```text
Read AGENTS.md, graphify-out/GRAPH_REPORT.md, board.yaml, and .agents/briefs/kepler_wave1_brief.md.
Execute Issue #2 inside an isolated worktree following all 7 stacks:
- Query Graphify before raw grep.
- Follow pstack 5-element contract and astack TDD (write failing tests in tests/ first).
- Enforce PrivacyTier.LOCAL_ONLY, zero third-party deps in pyproject.toml, and Windows ARM64 stdlib compatibility.
- Keep dev_stack_unslop.py >= 80 and run `python tools/devstack/ci_gate.py --strict` before handoff.
- Do NOT push to remote; hand off to qc-auditor (.agents/agents/qc-auditor.md) with Tested vs. Unmeasured paths and a DoIA/SAFO summary (Refs #2 + threat-model line).
```
