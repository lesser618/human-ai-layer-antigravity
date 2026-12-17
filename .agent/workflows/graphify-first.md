---
description: Rebuild and query the local Graphify AST/semantic knowledge graph before touching code or running raw grep.
---

# /graphify-first

1. Rebuild the local Graphify knowledge graph (zero external installs required):
   ```powershell
   python tools/devstack/graphify_repo_map.py --root . --out-dir graphify-out --json
   ```
2. Inspect `graphify-out/GRAPH_REPORT.md` for structural hubs and fan-in/fan-out.
3. Query target symbols and blast radius before editing:
   ```powershell
   python tools/devstack/graphify_repo_map.py --root . --query kernel --json
   python tools/devstack/graphify_repo_map.py --root . --blast-radius src/human_ai_layer/protocol.py --json
   ```
4. Tag findings as `EXTRACTED` vs. `INFERRED` with `file:line` provenance.
