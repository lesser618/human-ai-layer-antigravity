# DoIA Brief — Antigravity Wave 4 (Issue #5: Anthropic & MCP Tool-Bridge Southbound Drivers)

MODEL: gemini-2.5-flash (explicit; never inherit)
LOCAL-LLM: ollama/llama3.2:3b (local fallback & verification via ci_gate.py)
ROLE: implementer
PACK: antigravity-win-arm64-southbound-wave4
SPEND: $0.25 max
FIX-CAP: 2 rounds
NO-PUSH: true (isolated worktree only; Tier 2 HITL required for merge/push)
REFS: #5
THREAT-MODEL: Strict LOCAL_ONLY cloud block; redact secrets before any remote API call.

## pstack 5-Element Prompt Contract
1. **Goal:** Add `AnthropicDriver` (`src/human_ai_layer/models/anthropic.py`) and `McpBridgeDriver` (`src/human_ai_layer/models/mcp_bridge.py`) behind `ModelRouter`, with `redact_secrets()` egress scrubbing, `GET /mcp/tools`, `POST /mcp/call`, and `hal ask --mcp-tool`.
2. **Context (Graphify-first):** Inspected `models/base.py`, `models/router.py`, `models/__init__.py`, `config.py`, `privacy.py`, `daemon.py`.
3. **Constraints:** Zero third-party Python dependencies (`dependencies = []`), strict `PrivacyTier.LOCAL_ONLY` cloud block at both `ModelRouter` and driver levels, `dev_stack_unslop.py >= 80`, max cyclomatic complexity <= 15.
4. **TDD Acceptance (astack):** Failing-first tests in `tests/test_wave4_anthropic_and_mcp.py` proving Anthropic Messages + SSE streaming with secret redaction, `LOCAL_ONLY` hard-blocking, loopback & stdio MCP JSON-RPC 2.0, remote MCP secret scrubbing, and daemon `/mcp/tools` + `/mcp/call`.
5. **Verification Gate (mstack + gstack + DoIA + SAFO):** `ci_gate.py --root . --strict` (7/7 PASS), independent `qc-auditor` adversarial review, and live Windows ARM64 daemon `/models` + `/mcp/tools` verification.
