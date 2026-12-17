# DoIA Brief — Antigravity Wave 2 (Issue #1: Windows ARM64 System-Tray & Toast Surface)

MODEL: gemini-2.5-flash (explicit; never inherit)
LOCAL-LLM: ollama/llama3.2:3b (local fallback & draft verification via ci_gate.py)
ROLE: implementer
PACK: antigravity-win-arm64-northbound-surface
SPEND: $0.25 max
FIX-CAP: 2 rounds
NO-PUSH: true (isolated worktree only; Tier 2 HITL required for merge/push)
REFS: #1
THREAT-MODEL: Toast notifications MUST NEVER display PrivacyTier.LOCAL_ONLY content, raw clipboard previews, or unredacted secrets on desktop or lock-screen surfaces; all PowerShell/WinRT invocation arguments MUST be safely escaped or passed via UTF-16LE Base64 (`-EncodedCommand`) to eliminate command injection.

## pstack 5-Element Prompt Contract
1. **Goal:** Add a zero-dependency Northbound output surface (`src/human_ai_layer/surfaces/win_toast.py` + `scripts/tray_surface.ps1`) that renders `CognitiveDelta` responses on Windows ARM64 according to `AttentionScheduler` channels (`INTERRUPT`/`AMBIENT` -> native Windows Toast notification via WinRT PowerShell bridge; `QUEUE` -> queued for tray menu inspection; `SILENT` -> suppressed), plus a lightweight Windows System-Tray script (`System.Windows.Forms.NotifyIcon`) with menu actions for Status, Pause/Resume Ambient Polling, Quick Ask dialog (`POST /intent`), and Quit.
2. **Context (Graphify-first):** Run `/graphify-first` and inspect `graphify-out/GRAPH_REPORT.md`, `src/human_ai_layer/protocol.py`, `src/human_ai_layer/kernel.py`, `src/human_ai_layer/daemon.py`, and `src/human_ai_layer/privacy.py`.
3. **Constraints:**
   - Zero third-party Python dependencies (`pyproject.toml` keeps `dependencies = []`); Windows ARM64 native stdlib + built-in PowerShell/WinRT only.
   - Graceful no-op/dry-run degradation on non-Windows hosts so CI stays 100% cross-platform.
   - Enforce `PrivacyTier.LOCAL_ONLY` & `privacy.redact_text()` before any toast payload is constructed; pass PowerShell payloads via UTF-16LE Base64 `-EncodedCommand` (never string-interpolated shell commands).
   - Keep `dev_stack_unslop.py >= 80`, max cyclomatic complexity <= 15, and `contextlib.closing` on any SQLite access.
4. **TDD Acceptance (astack):** Run `/tdd-slice` — write failing unit tests in `tests/test_win_surface.py` proving:
   - `DeliveryChannel.SILENT` and `DeliveryChannel.QUEUE` never trigger a toast dispatch.
   - `DeliveryChannel.INTERRUPT` and `DeliveryChannel.AMBIENT` format a redacted, XML-escaped WinRT toast payload and invoke the runner abstraction cleanly.
   - `PrivacyTier.LOCAL_ONLY` deltas are blocked or sanitized to a generic notice (`"Local update ready in daemon"`) with zero secret/clipboard leakage.
   - Non-Windows hosts degrade cleanly without raising exceptions.
5. **Verification Gate (mstack + gstack + DoIA + SAFO):** Run `/seven-stack-ci` (7/7 PASS), `/doia-review`, and `/safo-ship`. Explicitly separate **Tested** (unit + mocked runner + HTTP queue endpoint) vs. **Unmeasured** (live Windows ARM64 desktop toast & tray rendering, with a 3-step manual smoke-test checklist).