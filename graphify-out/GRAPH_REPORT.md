# GRAPH_REPORT — issue2_antigravity_wave1

- **Schema Version:** `graphify-pcos.v1.0`
- **Graphify Engine:** `0.1.0-pcos-stdlib`
- **Nodes:** `270` | **Edges:** `248`
- **Confidence Breakdown:** `{"EXTRACTED": 215, "INFERRED": 33}`

## Top Structural Hubs (Highest Fan-In)

| Module / Doc | Kind | Fan-In | Fan-Out |
| :--- | :--- | ---: | ---: |
| `md:AGENTS.md` | `doc` | 7 | 1 |
| `py:src/human_ai_layer/kernel.py` | `python_module` | 4 | 6 |
| `py:src/human_ai_layer/protocol.py` | `python_module` | 3 | 9 |
| `py:tools/devstack/dev_stack_unslop.py` | `python_module` | 2 | 49 |
| `py:tools/devstack/dev_stack_gates.py` | `python_module` | 2 | 22 |
| `py:tools/devstack/graphify_repo_map.py` | `python_module` | 2 | 21 |
| `py:tests/test_human_ai_layer.py` | `python_module` | 2 | 9 |
| `py:src/human_ai_layer/daemon.py` | `python_module` | 2 | 1 |
| `py:src/human_ai_layer/models/router.py` | `python_module` | 2 | 1 |
| `py:tools/devstack/kepler_worktree_ctl.py` | `python_module` | 1 | 13 |
| `md:.agents/briefs/antigravity_wave1_brief.md` | `doc` | 1 | 4 |
| `py:src/human_ai_layer/models/base.py` | `python_module` | 1 | 3 |
| `md:KEPLER_HANDOFF.md` | `doc` | 1 | 2 |
| `md:.agent/rules/00-human-ai-layer.md` | `doc` | 1 | 1 |
| `py:src/human_ai_layer/store.py` | `python_module` | 1 | 1 |

## Suggested Agent Queries

- `python3 graphify_repo_map.py --root . --blast-radius rust_bridge`
- `python3 graphify_repo_map.py --root . --blast-radius swarm_ctl`
- `python3 graphify_repo_map.py --root . --query execute_v12_wave`
