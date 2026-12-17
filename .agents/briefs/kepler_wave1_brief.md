# DoIA Brief — Kepler Wave 1 (Issue #2: Local Ollama CommonGround Summarizer)

MODEL: gemini-2.5-flash (explicit; never inherit)
LOCAL-LLM: ollama/llama3.2:3b (draft & local summarization target; verified by ci_gate.py)
ROLE: implementer
PACK: windows-arm64-stdlib-daemon
SPEND: $0.25 max
FIX-CAP: 2 rounds
NO-PUSH: true (commit only in isolated Kepler worktree; human approves merge/push)
REFS: #2
THREAT-MODEL: Background summarizer MUST enforce PrivacyTier.LOCAL_ONLY and never transmit raw ambient events or clipboard previews to cloud endpoints.

## pstack 5-Element Prompt Contract
1. **Goal:** Add a background `CommonGroundCompactor` that periodically condenses `VolatileRingBuffer` events into a concise rolling summary using a strictly local `ModelDriver` (`ollama` or `mock`), exposing `rolling_summary` in `CommonGroundSnapshot` and `GET /state`.
2. **Context (Graphify-first):** Inspect `graphify-out/GRAPH_REPORT.md`, `src/human_ai_layer/kernel.py`, `src/human_ai_layer/protocol.py`, and `src/human_ai_layer/daemon.py` before editing.
3. **Constraints:** Zero third-party dependencies (`pyproject.toml` stays `dependencies = []`), Windows ARM64 native, `PrivacyTier.LOCAL_ONLY` hard-enforced, `dev_stack_unslop.py` score >= 80, max cyclomatic complexity <= 15.
4. **TDD Acceptance (astack):** Write failing tests in `tests/test_human_ai_layer.py` proving (a) compaction runs locally and updates `GET /state`, and (b) cloud drivers are never invoked even if Ollama is offline.
5. **Verification Gate (mstack):** Run `python tools/devstack/ci_gate.py --strict` and hand off to `qc-auditor` with Tested vs. Unmeasured paths listed.
