---
name: graphify-knowledge-graph
description: Encodes Graphify-Labs/graphify local AST + semantic knowledge-graph workflow (query-before-grep, EXTRACTED vs INFERRED edge discipline, PR blast-radius analysis, and graphify-out artifacts).
---
# Graphify — Local Structural Knowledge Graph

Source: `Graphify-Labs/graphify` (Apache-2.0, PyPI `graphifyy`; companion integrations: `graphify-antigravity`, `Graphify-gemini-extension`).

## Core Rules
1. **Query the Graph Before Raw Grep:** Before burning tokens reading raw files across the repo, query the structural knowledge graph for callers, importers, and cross-module edges:
   - Native stdlib repo map (zero dependencies): `python3 graphify_repo_map.py --root . --query <symbol> --blast-radius <module> --json`
   - Full upstream CLI (when installed locally via `uv tool install graphifyy`): `graphify query "<question>"` or `/graphify .`
2. **Epistemic Edge Provenance (`EXTRACTED` vs `INFERRED`):** Every graph edge must carry `EXTRACTED` (deterministic AST/Rust import or definition) vs `INFERRED` (Markdown doc or semantic link) plus `file:line` provenance. Never present `INFERRED` links as verified runtime calls without checking code.
3. **PR & Refactor Blast-Radius Gate:** Before refactoring any shared spine module (`swarm_ctl.py`, `rust_bridge.py`, `workbench_server.py`, `core_engine.py`), run `--blast-radius <module>` (or `graphify prs --triage` / `graphify prs --conflicts`) and include impacted callers in the test slice.
4. **FW-T3 Isolation & Clean Repo Hygiene:** Never index `.shadow/vault.db*` or sensitive private data into `graphify-out/`. Keep generated `graphify-out/{graph.json, GRAPH_REPORT.md, graph.html}` local or excluded from release archives; `graph.html` must remain 100% zero-CDN.
