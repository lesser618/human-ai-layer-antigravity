# Google Antigravity Handoff Kit — `human-ai-layer` (Windows ARM64 + Full 7-Stack)

Everything needed to unpack `human-ai-layer` on your **Windows ARM64** laptop, open it in **Google Antigravity** (IDE or `agy` CLI), and run all 7 developer-stack workflows (`gstack`, `pstack`, `mstack`, `astack`, `Graphify`, `SAFO`, `DoIA`) immediately.

---

## 1. Unpack, Initialize Git & Verify (Windows ARM64 PowerShell)

```powershell
Expand-Archive -Path .\human_ai_layer_v0_1_antigravity_7stack.zip -DestinationPath .
cd .\human-ai-layer
git init -b main
git add .
git commit -m "chore: bootstrap human-ai-layer v0.1.0 with Antigravity + Win ARM64 + 7-stack harness"

powershell -ExecutionPolicy Bypass -File .\scripts\setup_win_arm64.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\antigravity_verify.ps1
```

Edit `.env` to add `GEMINI_API_KEY` (optional) and/or confirm `OLLAMA_HOST=http://127.0.0.1:11434`. Start the local ambient daemon (`http://127.0.0.1:8787`) anytime:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_daemon.ps1
```

---

## 2. Native Antigravity Discovery Map

When you open `human-ai-layer` in **Google Antigravity** (`agy .` or **File → Open Folder**), it automatically loads:
- **Always-On Rule:** `.agent/rules/00-human-ai-layer.md` (mirrors `AGENTS.md` `<=200`-word constitution + `Tier 0–2` autonomy + `FW-T1/T2/T3` firewall).
- **Native Slash Workflows (`.agent/workflows/`):**
  - `/graphify-first` — Rebuild and query `graphify-out/` before raw grep.
  - `/tdd-slice` — Run a `pstack` 5-element + `astack` failing-test-first slice.
  - `/seven-stack-ci` — Run `tools/devstack/ci_gate.py --strict` for a deterministic **mstack** 4-state verdict.
  - `/doia-review` — Run adversarial **DoIA v0.4.0** review (`blocking`/`important`/`minor`, 2-round fix cap).
  - `/safo-ship` — Verify **SAFO** `board.yaml` (`Refs #n` + `threat-model:`), `agents.yaml`, and **gstack** Tested vs. Unmeasured paths.
- **Portable Roles & Skills (`.agents/`):** `.agents/agents/{builder,qc-auditor,shadow-partner}.md`, all 7 portable skills in `.agents/skills/`, and `.agents/briefs/antigravity_wave1_brief.md`.

### Optional Upstream Graphify Extension for Antigravity
The built-in stdlib `tools/devstack/graphify_repo_map.py` works out of the box with zero installs. If you also want upstream `Graphify-Labs/graphify-antigravity`:
```powershell
uv tool install graphifyy
graphify install
```

---

## 3. Isolated Worktree Dispatch (Windows ARM64)

Never edit directly on `main`. Spin up a clean worktree for Issue `#2` (or any `board.yaml` item) in one command:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\antigravity_dispatch.ps1 -IssueId 2 -BranchSlug local-compactor
```

This creates `.shadow\worktrees\issue-2-local-compactor`, refreshes `graphify-out/`, verifies `agy --version` (if installed), and opens the worktree in Antigravity.

---

## 4. Copy-Paste Antigravity Wave 1 Kickoff Prompt

Paste this directly into **Google Antigravity** chat inside the worktree:

```text
Follow .agent/rules/00-human-ai-layer.md and AGENTS.md.
Read .agents/briefs/antigravity_wave1_brief.md, board.yaml, and graphify-out/GRAPH_REPORT.md.
Execute Issue #2 using the workspace slash workflows in order:
1. Run /graphify-first to inspect kernel.py, protocol.py, and daemon.py blast radius.
2. Run /tdd-slice (astack failing test first in tests/, stdlib-only, PrivacyTier.LOCAL_ONLY enforced, dev_stack_unslop.py >= 80).
3. Run /seven-stack-ci and confirm 7/7 stages PASS.
4. Run /doia-review and /safo-ship (Refs #2 + threat-model line, Tested vs. Unmeasured paths, NO-PUSH).
```
