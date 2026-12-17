# human-ai-layer

A **domain-agnostic Human-AI abstraction layer** designed to grow into a multi-surface daemon, pre-wired for **GitKraken Kepler**, **Windows ARM64**, and the full **7-repo developer stack** (`pstack`, `gstack`, `mstack`, `astack`, `Graphify`, `SAFO`, `DoIA`).

- **Zero mandatory dependencies** — pure Python 3.11+ stdlib so it runs natively on **Windows ARM64** with zero C compilation.
- **All available ambient information** — native Windows ARM64 `ctypes` collectors (foreground window/PID, idle ms, hashed + redacted clipboard, battery/power), filesystem watcher, host telemetry, and HTTP ingest (`POST /event`).
- **Model interoperability** — built-in **Ollama** (local), **Gemini** (REST API), and generic **OpenAI-compatible** drivers behind a privacy-enforcing `ModelRouter`.
- **Kepler + Any-ADE Ready** — see **`KEPLER_HANDOFF.md`** for the copy-paste kickoff prompt, `AGENTS.md` (with pointers for Claude Code, Cursor, Windsurf, Copilot), `.agents/agents/`, `.agents/skills/`, `board.yaml`, `agents.yaml`, and `graphify-out/`.

## Quick Start (Windows ARM64)

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_win_arm64.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\kepler_verify.ps1
```

Edit `.env` to add `GEMINI_API_KEY` (optional) and/or `OLLAMA_HOST`, then start the local daemon (`http://127.0.0.1:8787`):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_daemon.ps1
```

## 7-Stack Verification Commands
```powershell
python tools\devstack\ci_gate.py --root . --strict
python tools\devstack\graphify_repo_map.py --root . --out-dir graphify-out
python tools\devstack\dev_stack_unslop.py --scan src\human_ai_layer --strict
python tools\devstack\kepler_worktree_ctl.py --root . lint
```
