# Architecture — Human-AI Abstraction Layer (`human-ai-layer`)

## Purpose
Models are bursty, high-bandwidth, probabilistic, and heterogeneous. Humans are single-threaded in conscious attention, continuous in implicit intent, bounded in working memory, and sovereign in agency.

`human-ai-layer` is the domain-agnostic **operating-system layer** that sits between them:

```
  [ Any Human Surface: Windows Desktop, CLI, IDE, Voice, Browser, AR ]
                                   │
                    AmbientEvent / IntentSignal
                                   ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                    Core Kernel (stdlib)                      │
   │  PrivacyGuard  ──►  CommonGround (SQLite WAL + RAM ring)     │
   │       │                  │                                   │
   │       ▼                  ▼                                   │
   │  IntentCodec  ◄──►  AttentionScheduler  ──►  AgencyGate      │
   └──────────────────────────────┬───────────────────────────────┘
                                  │  ModelRequest / ModelResponse
                                  ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                  Southbound ModelRouter                      │
   │    [Ollama (local)]  [Gemini (API)]  [OpenAI-Compat]  [...]  │
   └──────────────────────────────────────────────────────────────┘
```

## Five Kernel Primitives
1. **CommonGround (`store.py`, `kernel.py`):** Live bidirectional representation of active focus, recent ambient events, workspace changes, power/idle state, and distilled context.
2. **IntentCodec (`kernel.py`):**
   - *Human → AI:* Expands short/sparse prompts with relevant `CommonGround` context while honoring `PrivacyTier`.
   - *AI → Human:* Compresses verbose outputs into a `CognitiveDelta` (concise summary, calibrated confidence, recommended action, channel).
3. **AttentionScheduler (`kernel.py`):** Estimates cognitive load and decides delivery channel (`silent`, `ambient`, `inline`, `queue`, or `interrupt`).
4. **AgencyGate (`kernel.py`):** Enforces delegation boundary (`inform`, `propose`, `act_with_rollback`, `autonomous`) independent of model or domain.
5. **ModelRouter (`models/router.py`):** Routes requests across local and cloud drivers with privacy enforcement (`LOCAL_ONLY` never hits a cloud endpoint), latency preferences, and automatic fallback.

## Local Daemon HTTP API (`127.0.0.1:8787`)
| Endpoint | Method | Purpose |
| :--- | :--- | :--- |
| `/health` | `GET` | Host/arch info, uptime, active adapters, model availability |
| `/state` | `GET` | Current `CommonGroundSnapshot` (redacted) |
| `/models` | `GET` | Registered Southbound drivers and capabilities |
| `/event` | `POST` | Push an `AmbientEvent` from any external surface |
| `/intent` | `POST` | Submit an `IntentSignal`, receive a `CognitiveDelta` |

## Adding Interoperability
- **New Model Driver:** Subclass `ModelDriver` (`models/base.py`), implement `capabilities()`, `is_available()`, `generate()`, and register it in `ModelRouter.from_config()`.
- **New Ambient Surface:** Subclass `AmbientAdapter` (`ambient/base.py`) or `POST` JSON to `http://127.0.0.1:8787/event`.
