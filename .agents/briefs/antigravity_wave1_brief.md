# DoIA Brief — Antigravity Wave 1 (Issue #2: Local Ollama CommonGround Summarizer)

MODEL: gemini-2.5-flash (explicit; never inherit)
LOCAL-LLM: ollama/llama3.2:3b (local summarization target; verified via ci_gate.py)
ROLE: implementer
PACK: antigravity-win-arm64-stdlib-daemon
SPEND: $0.25 max
FIX-CAP: 2 rounds
NO-PUSH: true (isolated worktree only; Tier 2 HITL required for merge/push)
REFS: #2
THREAT-MODEL: Background CommonGround compactor MUST enforce PrivacyTier.LOCAL_ONLY and never transmit raw ambient buffers or clipboard previews to cloud endpoints.

## pstack 5-Element Prompt Contract
1. **Goal:** Add a background `CommonGroundCompactor` that periodically condenses `VolatileRingBuffer` events into a concise `rolling_summary` via a strictly local `ModelDriver` (`ollama` or `mock`), surfaced in `CommonGroundSnapshot` and `GET /state`.
2. **Context (Graphify-first):** Run `/graphify-first` and inspect `graphify-out/GRAPH_REPORT.md`, `src/human_ai_layer/kernel.py`, `src/human_ai_layer/protocol.py`, and `src/human_ai_layer/daemon.py`.
3. **Constraints:** Zero third-party deps (`pyproject.toml` keeps `dependencies = []`), Windows ARM64 native, `PrivacyTier.LOCAL_ONLY` hard-enforced, `dev_stack_unslop.py >= 80`, max cyclomatic complexity <= 15.
4. **TDD Acceptance (astack):** Run `/tdd-slice` — write failing tests in `tests/test_human_ai_layer.py` proving (a) local compaction updates `GET /state`, and (b) cloud drivers are never invoked even when Ollama is unavailable.
5. **Verification Gate (mstack + DoIA + SAFO):** Run `/seven-stack-ci` and `/doia-review`, then emit `/safo-ship` with Tested vs. Unmeasured paths.
