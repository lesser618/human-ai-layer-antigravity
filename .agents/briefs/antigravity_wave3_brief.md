# DoIA Brief — Antigravity Wave 3 (Issue #4: Streaming SSE /intent + Issue #3: Push-to-Talk Audio Adapter)

MODEL: gemini-2.5-flash (explicit; never inherit)
LOCAL-LLM: ollama/llama3.2:3b (local streaming & PTT verification via ci_gate.py)
ROLE: implementer
PACK: antigravity-win-arm64-multisurface-wave3
SPEND: $0.25 max
FIX-CAP: 2 rounds
NO-PUSH: true (isolated worktree only; Tier 2 HITL required for merge/push)
REFS: #3, #4
THREAT-MODEL: Loopback-only 127.0.0.1 bind & client check on SSE /intent/stream with eager PrivacyTier.LOCAL_ONLY enforcement before opening token stream; volatile RAM audio frames only (bytearray + ctypes buffer zeroed in-place in finally:) with zero raw audio persisted to disk or SQLite.

## pstack 5-Element Prompt Contract
1. **Goal:** Add incremental SSE streaming (`POST /intent/stream`, `POST /intent` with `stream=true`, `hal ask --stream`) across `ModelRouter`, `OllamaDriver`, `GeminiDriver`, `OpenAICompatDriver`, `MockModelDriver`, and `CognitiveKernel`, plus a volatile-RAM Push-to-Talk audio adapter (`src/human_ai_layer/ambient/audio_ptt.py`, `GET/POST /ptt`, `hal ptt`, and tray Push-to-Talk action).
2. **Context (Graphify-first):** Inspected `graphify-out/GRAPH_REPORT.md`, `protocol.py`, `kernel.py`, `daemon.py`, `models/{base,router,ollama,gemini,openai_compat,mock}.py`, `ambient/{base,hub}.py`.
3. **Constraints:** Zero third-party Python dependencies (`dependencies = []`), no `audioop`, Windows ARM64 `winmm.dll` 64-bit safe `ctypes`, `dev_stack_unslop.py >= 80`, max cyclomatic complexity <= 15.
4. **TDD Acceptance (astack):** Failing-first tests in `tests/test_wave3_stream_and_ptt.py` proving SSE streaming, eager `LOCAL_ONLY` privacy, loopback guard, VAD + RAM zeroization, zero SQLite/disk audio persistence, and CLI `--stream`.
5. **Verification Gate (mstack + gstack + DoIA + SAFO):** `ci_gate.py --root . --strict` (7/7 PASS), independent `qc-auditor` adversarial review, and live Windows ARM64 SSE + PTT probe.
