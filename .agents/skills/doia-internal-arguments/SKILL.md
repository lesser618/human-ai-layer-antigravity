---
name: doia-internal-arguments
description: Encodes ChiefGyk3D/department-of-internal-arguments (DoIA v0.4.0) separated process roles, domain-pack dispatches, mandatory MODEL report verification, and second-agent adversarial disagreement.
---
# DoIA — Department of Internal Arguments

Source: `ChiefGyk3D/department-of-internal-arguments` ("the best thing a second agent can do for the first one is disagree with it").

## Core Rules
1. **Separate Process Roles from Domain Packs:** Never mutate a persona's core process role (`implementer`, `reviewer`, `adversarial_reviewer`, `transcriber`) when adding domain knowledge; attach a domain pack (e.g., `rust-core`, `mfsu-lab`, `perennial-quant`, `robotics-cnc`, `fw-t3-security`) per dispatch instead.
2. **Mandatory Second-Agent Disagreement:** For security-sensitive, schema-changing, or risky code (`Tier 1`/`Tier 2`), an `implementer` output must be challenged by an independent `adversarial_reviewer` (or `dev_stack_arena.py` / `adversarial_shadow_twin.py`) before merge.
3. **Explicit `MODEL:` Line & Brief Contract:** Every subagent brief must name its target model/tier (`pro`, `flash`, `local-ollama`), task card ID, owned paths, and done check. Every subagent report must include an explicit `MODEL:` line so the lead can verify the model that ran against the model dispatched.
4. **No Symlink Drift:** Generate/copy host-specific agent configs cleanly with ownership marker verification rather than symlinking shared prompt files across repositories.
