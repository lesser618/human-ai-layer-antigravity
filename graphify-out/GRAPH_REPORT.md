# GRAPH_REPORT — human-ai-layer

- **Schema Version:** `graphify-pcos.v1.0`
- **Graphify Engine:** `0.1.0-pcos-stdlib`
- **Nodes:** `324` | **Edges:** `311`
- **Confidence Breakdown:** `{"EXTRACTED": 258, "INFERRED": 53}`

## Top Structural Hubs (Highest Fan-In)

| Module / Doc | Kind | Fan-In | Fan-Out |
| :--- | :--- | ---: | ---: |
| `md:AGENTS.md` | `doc` | 7 | 1 |
| `py:src/human_ai_layer/kernel.py` | `python_module` | 6 | 6 |
| `py:src/human_ai_layer/protocol.py` | `python_module` | 5 | 10 |
| `py:src/human_ai_layer/daemon.py` | `python_module` | 5 | 2 |
| `py:src/human_ai_layer/models/router.py` | `python_module` | 3 | 1 |
| `py:tools/devstack/dev_stack_unslop.py` | `python_module` | 2 | 49 |
| `py:tools/devstack/dev_stack_gates.py` | `python_module` | 2 | 22 |
| `py:tools/devstack/graphify_repo_map.py` | `python_module` | 2 | 21 |
| `py:tests/test_human_ai_layer.py` | `python_module` | 2 | 9 |
| `py:src/human_ai_layer/privacy.py` | `python_module` | 2 | 7 |
| `py:src/human_ai_layer/models/base.py` | `python_module` | 2 | 3 |
| `py:tools/devstack/kepler_worktree_ctl.py` | `python_module` | 1 | 13 |
| `py:src/human_ai_layer/surfaces/win_toast.py` | `python_module` | 1 | 12 |
| `py:src/human_ai_layer/ambient/audio_ptt.py` | `python_module` | 1 | 10 |
| `py:tests/test_wave3_stream_and_ptt.py` | `python_module` | 1 | 8 |

## Suggested Agent Queries

- `python3 graphify_repo_map.py --root . --blast-radius rust_bridge`
- `python3 graphify_repo_map.py --root . --blast-radius swarm_ctl`
- `python3 graphify_repo_map.py --root . --query execute_v12_wave`
