#!/usr/bin/env python3
"""Graphify-compatible local knowledge-graph builder and blast-radius querier.

100% Python 3.11+ stdlib implementation aligned with Graphify-Labs/graphify:
- Deterministic AST extraction for Python (.py), structural parsing for Rust (.rs),
  and cross-reference linking for Markdown (.md).
- Every edge carries an explicit confidence tag (EXTRACTED vs INFERRED) and
  file:line provenance.
- Strict FW-T3 boundary enforcement: excludes .shadow/, vault.db*, .git/,
  target/, __pycache__/, and graphify-out/.
- Emits graphify-out/{graph.json, GRAPH_REPORT.md, graph.html} with zero external CDNs.
"""

from __future__ import annotations

import argparse
import ast
import html
import json
import re
import sys
import tempfile
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "graphify-pcos.v1.0"
GRAPHIFY_VERSION = "0.1.0-pcos-stdlib"

EXCLUDED_DIRS = frozenset({
    ".git",
    ".shadow",
    "__pycache__",
    ".pytest_cache",
    "target",
    "graphify-out",
    ".venv",
    "venv",
    "node_modules",
})
FORBIDDEN_FILES = frozenset({"vault.db", "vault.db-wal", "vault.db-shm"})

_RUST_MOD_RE = re.compile(r"^\s*(?:pub\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;")
_RUST_FN_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)")
_RUST_STRUCT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum)\s+([A-Za-z_][A-Za-z0-9_]*)")
_RUST_USE_RE = re.compile(r"^\s*(?:pub\s+)?use\s+crate::([A-Za-z_][A-Za-z0-9_]*)")
_MD_REF_RE = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|rs|md|html|json|toml))`")


def _is_excluded(rel_path: Path) -> bool:
    """Return True if the relative path crosses FW-T3 or ignored directories."""
    if any(part in EXCLUDED_DIRS for part in rel_path.parts):
        return True
    if rel_path.name in FORBIDDEN_FILES or rel_path.name.startswith("vault.db"):
        return True
    return False


def _discover_sources(root: Path) -> list[Path]:
    """Return sorted repo source files (.py, .rs, .md) respecting FW-T3 exclusions."""
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if _is_excluded(rel):
            continue
        if path.suffix in {".py", ".rs", ".md"}:
            found.append(path)
    found.sort(key=lambda p: p.relative_to(root).as_posix())
    return found


def _collect_py_calls(node: ast.AST) -> list[tuple[str, int]]:
    """Extract simple function/method call names with line numbers from an AST subtree."""
    calls: list[tuple[str, int]] = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        lineno = getattr(child, "lineno", 1)
        if isinstance(child.func, ast.Name):
            calls.append((child.func.id, lineno))
        elif isinstance(child.func, ast.Attribute):
            calls.append((child.func.attr, lineno))
    return calls


def _extract_python_file(
    path: Path,
    rel_posix: str,
    known_py_modules: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract module, class, function nodes and EXTRACTED edges from a Python file."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    mod_name = path.stem
    mod_id = f"py:{rel_posix}"
    nodes.append({
        "id": mod_id,
        "kind": "python_module",
        "name": mod_name,
        "file": rel_posix,
        "line": 1,
    })

    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=rel_posix)
    except SyntaxError:
        return nodes, edges

    for stmt in tree.body:
        _extract_py_top_stmt(stmt, mod_id, rel_posix, known_py_modules, nodes, edges)
    return nodes, edges


def _extract_py_top_stmt(
    stmt: ast.stmt,
    mod_id: str,
    rel_posix: str,
    known_py_modules: set[str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> None:
    """Process one top-level Python AST statement into nodes and edges."""
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            top = alias.name.split(".")[0]
            if top in known_py_modules:
                edges.append(_make_edge(mod_id, f"py:{top}.py", "IMPORTS", "EXTRACTED", rel_posix, stmt.lineno))
    elif isinstance(stmt, ast.ImportFrom) and stmt.module:
        top = stmt.module.split(".")[0]
        if top in known_py_modules:
            edges.append(_make_edge(mod_id, f"py:{top}.py", "IMPORTS", "EXTRACTED", rel_posix, stmt.lineno))
    elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        fn_id = f"{mod_id}::{stmt.name}"
        nodes.append({"id": fn_id, "kind": "function", "name": stmt.name, "file": rel_posix, "line": stmt.lineno})
        edges.append(_make_edge(mod_id, fn_id, "DEFINES", "EXTRACTED", rel_posix, stmt.lineno))
    elif isinstance(stmt, ast.ClassDef):
        cls_id = f"{mod_id}::{stmt.name}"
        nodes.append({"id": cls_id, "kind": "class", "name": stmt.name, "file": rel_posix, "line": stmt.lineno})
        edges.append(_make_edge(mod_id, cls_id, "DEFINES", "EXTRACTED", rel_posix, stmt.lineno))


def _extract_rust_file(
    path: Path,
    rel_posix: str,
    rust_mod_index: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract Rust module, struct/enum, fn nodes and EXTRACTED edges."""
    mod_id = f"rs:{rel_posix}"
    nodes: list[dict[str, Any]] = [{
        "id": mod_id,
        "kind": "rust_module",
        "name": path.stem,
        "file": rel_posix,
        "line": 1,
    }]
    edges: list[dict[str, Any]] = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for lineno, line in enumerate(lines, start=1):
        _parse_rust_line(line, lineno, mod_id, rel_posix, rust_mod_index, nodes, edges)
    return nodes, edges


def _parse_rust_line(
    line: str,
    lineno: int,
    mod_id: str,
    rel_posix: str,
    rust_mod_index: dict[str, str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> None:
    """Parse one Rust source line for mod/use/fn/struct declarations."""
    mod_match = _RUST_MOD_RE.match(line)
    if mod_match:
        target = rust_mod_index.get(mod_match.group(1))
        if target and target != mod_id:
            edges.append(_make_edge(mod_id, target, "DECLARES_MOD", "EXTRACTED", rel_posix, lineno))
        return
    use_match = _RUST_USE_RE.match(line)
    if use_match:
        target = rust_mod_index.get(use_match.group(1))
        if target and target != mod_id:
            edges.append(_make_edge(mod_id, target, "IMPORTS", "EXTRACTED", rel_posix, lineno))
        return
    struct_match = _RUST_STRUCT_RE.match(line)
    if struct_match:
        name = struct_match.group(1)
        sid = f"{mod_id}::{name}"
        nodes.append({"id": sid, "kind": "rust_type", "name": name, "file": rel_posix, "line": lineno})
        edges.append(_make_edge(mod_id, sid, "DEFINES", "EXTRACTED", rel_posix, lineno))
        return
    fn_match = _RUST_FN_RE.match(line)
    if fn_match:
        name = fn_match.group(1)
        fid = f"{mod_id}::{name}"
        nodes.append({"id": fid, "kind": "rust_fn", "name": name, "file": rel_posix, "line": lineno})
        edges.append(_make_edge(mod_id, fid, "DEFINES", "EXTRACTED", rel_posix, lineno))


def _extract_markdown_file(
    path: Path,
    rel_posix: str,
    file_index: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract Markdown doc nodes and INFERRED references to code/doc files."""
    doc_id = f"md:{rel_posix}"
    nodes: list[dict[str, Any]] = [{
        "id": doc_id,
        "kind": "doc",
        "name": path.name,
        "file": rel_posix,
        "line": 1,
    }]
    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for lineno, line in enumerate(lines, start=1):
        for ref in _MD_REF_RE.findall(line):
            target = file_index.get(ref) or file_index.get(Path(ref).name)
            if target and target != doc_id and (doc_id, target) not in seen:
                seen.add((doc_id, target))
                edges.append(_make_edge(doc_id, target, "DOCUMENTS", "INFERRED", rel_posix, lineno))
    return nodes, edges


def _make_edge(
    source: str,
    target: str,
    relation: str,
    confidence: str,
    file_path: str,
    line: int,
) -> dict[str, Any]:
    """Build a canonical Graphify-compatible typed edge record."""
    return {
        "source": source,
        "target": target,
        "relation": relation,
        "confidence": confidence,
        "provenance": f"{file_path}:{line}",
    }


def _dedupe_edges(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate edges while preserving deterministic ordering."""
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for edge in edges:
        key = (edge["source"], edge["target"], edge["relation"], edge["confidence"])
        if key not in seen:
            seen.add(key)
            unique.append(edge)
    return unique


def _compute_stats(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute summary counts, degree rankings, and confidence breakdown."""
    kind_counts: dict[str, int] = defaultdict(int)
    for node in nodes:
        kind_counts[node["kind"]] += 1

    in_degree: dict[str, int] = defaultdict(int)
    out_degree: dict[str, int] = defaultdict(int)
    confidence_counts: dict[str, int] = defaultdict(int)
    for edge in edges:
        out_degree[edge["source"]] += 1
        in_degree[edge["target"]] += 1
        confidence_counts[edge["confidence"]] += 1

    hubs = sorted(
        (
            {
                "id": node["id"],
                "name": node["name"],
                "kind": node["kind"],
                "in_degree": in_degree[node["id"]],
                "out_degree": out_degree[node["id"]],
            }
            for node in nodes
            if node["kind"] in {"python_module", "rust_module", "doc"}
        ),
        key=lambda item: (-item["in_degree"], -item["out_degree"], item["id"]),
    )[:15]

    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "kinds": dict(sorted(kind_counts.items())),
        "confidence": dict(sorted(confidence_counts.items())),
        "top_hubs": hubs,
    }


def _build_file_index(root: Path, sources: list[Path]) -> dict[str, str]:
    """Map relative POSIX paths and basenames to canonical graph node IDs."""
    prefix_map = {".py": "py", ".rs": "rs", ".md": "md"}
    index: dict[str, str] = {}
    for path in sources:
        prefix = prefix_map.get(path.suffix)
        if not prefix:
            continue
        rel = path.relative_to(root).as_posix()
        node_id = f"{prefix}:{rel}"
        index[rel] = node_id
        index[path.name] = node_id
    return index


def build_repo_graph(root: Path) -> dict[str, Any]:
    """Build a deterministic Graphify-compatible knowledge graph for root."""
    root = root.resolve()
    sources = _discover_sources(root)
    py_files = [path for path in sources if path.suffix == ".py"]
    rs_files = [path for path in sources if path.suffix == ".rs"]
    md_files = [path for path in sources if path.suffix == ".md"]

    known_py_modules = {path.stem for path in py_files if path.parent == root}
    rust_mod_index = {path.stem: f"rs:{path.relative_to(root).as_posix()}" for path in rs_files}
    file_index = _build_file_index(root, sources)

    all_nodes: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []

    for path in py_files:
        nodes, edges = _extract_python_file(path, path.relative_to(root).as_posix(), known_py_modules)
        all_nodes.extend(nodes)
        all_edges.extend(edges)
    for path in rs_files:
        nodes, edges = _extract_rust_file(path, path.relative_to(root).as_posix(), rust_mod_index)
        all_nodes.extend(nodes)
        all_edges.extend(edges)
    for path in md_files:
        nodes, edges = _extract_markdown_file(path, path.relative_to(root).as_posix(), file_index)
        all_nodes.extend(nodes)
        all_edges.extend(edges)

    unique_edges = _dedupe_edges(all_edges)
    stats = _compute_stats(all_nodes, unique_edges)
    return {
        "schema_version": SCHEMA_VERSION,
        "graphify_version": GRAPHIFY_VERSION,
        "repo_name": root.name,
        "stats": stats,
        "nodes": all_nodes,
        "edges": unique_edges,
    }


def query_graph(graph: dict[str, Any], term: str, limit: int = 20) -> dict[str, Any]:
    """Search nodes and connected edges matching term (case-insensitive)."""
    needle = term.strip().lower()
    matches = [
        node for node in graph.get("nodes", [])
        if needle in node["name"].lower() or needle in node["id"].lower()
    ][:limit]
    match_ids = {node["id"] for node in matches}
    related_edges = [
        edge for edge in graph.get("edges", [])
        if edge["source"] in match_ids or edge["target"] in match_ids
    ][: limit * 3]
    return {
        "query": term,
        "match_count": len(matches),
        "matches": matches,
        "related_edges": related_edges,
    }


def compute_blast_radius(
    graph: dict[str, Any],
    target: str,
    max_depth: int = 3,
) -> dict[str, Any]:
    """Trace reverse dependencies (callers/importers/docs) up to max_depth hops."""
    needle = target.strip().lower()
    seeds = [
        node["id"]
        for node in graph.get("nodes", [])
        if node["id"].lower() == needle
        or node["name"].lower() == needle
        or node["file"].lower() == needle
    ]
    reverse_adj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in graph.get("edges", []):
        reverse_adj[edge["target"]].append(edge)

    visited: dict[str, int] = {seed: 0 for seed in seeds}
    queue: deque[tuple[str, int]] = deque((seed, 0) for seed in seeds)
    impacted_edges: list[dict[str, Any]] = []

    while queue:
        current, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for edge in reverse_adj.get(current, []):
            impacted_edges.append(edge)
            src = edge["source"]
            if src not in visited:
                visited[src] = depth + 1
                queue.append((src, depth + 1))

    impacted_nodes = sorted(
        ({"id": nid, "hop": hop} for nid, hop in visited.items() if hop > 0),
        key=lambda item: (item["hop"], item["id"]),
    )
    return {
        "target": target,
        "seeds": seeds,
        "max_depth": max_depth,
        "impacted_count": len(impacted_nodes),
        "impacted_nodes": impacted_nodes,
        "impacted_edges": impacted_edges,
    }


def render_graph_report(graph: dict[str, Any]) -> str:
    """Render Graphify-compatible GRAPH_REPORT.md summary."""
    stats = graph["stats"]
    lines = [
        f"# GRAPH_REPORT — {graph['repo_name']}",
        "",
        f"- **Schema Version:** `{graph['schema_version']}`",
        f"- **Graphify Engine:** `{graph['graphify_version']}`",
        f"- **Nodes:** `{stats['node_count']}` | **Edges:** `{stats['edge_count']}`",
        f"- **Confidence Breakdown:** `{json.dumps(stats['confidence'], sort_keys=True)}`",
        "",
        "## Top Structural Hubs (Highest Fan-In)",
        "",
        "| Module / Doc | Kind | Fan-In | Fan-Out |",
        "| :--- | :--- | ---: | ---: |",
    ]
    for hub in stats.get("top_hubs", []):
        lines.append(
            f"| `{hub['id']}` | `{hub['kind']}` | {hub['in_degree']} | {hub['out_degree']} |"
        )
    lines.extend([
        "",
        "## Suggested Agent Queries",
        "",
        "- `python3 graphify_repo_map.py --root . --blast-radius rust_bridge`",
        "- `python3 graphify_repo_map.py --root . --blast-radius swarm_ctl`",
        "- `python3 graphify_repo_map.py --root . --query execute_v12_wave`",
        "",
    ])
    return "\n".join(lines)


def render_graph_html(graph: dict[str, Any]) -> str:
    """Render self-contained zero-CDN graph.html viewer for top hubs and edges."""
    stats = graph["stats"]
    rows = []
    for hub in stats.get("top_hubs", []):
        rows.append(
            "<tr>"
            f"<td><code>{html.escape(hub['id'])}</code></td>"
            f"<td>{html.escape(hub['kind'])}</td>"
            f"<td>{hub['in_degree']}</td>"
            f"<td>{hub['out_degree']}</td>"
            "</tr>"
        )
    table_body = "\n".join(rows)
    repo_title = html.escape(graph["repo_name"])
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\">\n"
        "<head>\n"
        "<meta charset=\"utf-8\">\n"
        f"<title>Graphify Repo Map — {repo_title}</title>\n"
        "<style>"
        "body{font-family:system-ui,sans-serif;background:#0d1117;color:#e6edf3;margin:24px;}"
        "table{border-collapse:collapse;width:100%;max-width:960px;}"
        "th,td{border:1px solid #30363d;padding:8px 10px;text-align:left;}"
        "th{background:#161b22;}"
        "code{color:#79c0ff;}"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>Graphify Repo Map — {repo_title}</h1>\n"
        f"<p>Nodes: <strong>{stats['node_count']}</strong> | "
        f"Edges: <strong>{stats['edge_count']}</strong> | "
        f"Schema: <code>{html.escape(graph['schema_version'])}</code></p>\n"
        "<table>\n"
        "<thead><tr><th>Node ID</th><th>Kind</th><th>Fan-In</th><th>Fan-Out</th></tr></thead>\n"
        f"<tbody>\n{table_body}\n</tbody>\n"
        "</table>\n"
        "</body>\n"
        "</html>\n"
    )


def write_graphify_outputs(graph: dict[str, Any], out_dir: Path) -> dict[str, str]:
    """Write graph.json, GRAPH_REPORT.md, and zero-CDN graph.html into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "graph.json"
    report_path = out_dir / "GRAPH_REPORT.md"
    html_path = out_dir / "graph.html"

    json_path.write_text(json.dumps(graph, indent=2, sort_keys=True), encoding="utf-8")
    report_path.write_text(render_graph_report(graph), encoding="utf-8")
    html_path.write_text(render_graph_html(graph), encoding="utf-8")
    return {
        "graph_json": str(json_path),
        "graph_report": str(report_path),
        "graph_html": str(html_path),
    }


def run_demo(root: Path) -> dict[str, Any]:
    """Run a clean self-test writing outputs to a temporary directory."""
    graph = build_repo_graph(root)
    blast = compute_blast_radius(graph, "swarm_ctl", max_depth=2)
    with tempfile.TemporaryDirectory(prefix="graphify_demo_") as tmp:
        written = write_graphify_outputs(graph, Path(tmp))
        files_verified = all(Path(p).is_file() for p in written.values())
    return {
        "verdict": "PASS" if files_verified and graph["stats"]["node_count"] > 0 else "FAIL",
        "schema_version": graph["schema_version"],
        "stats": graph["stats"],
        "sample_blast_radius": {
            "target": blast["target"],
            "impacted_count": blast["impacted_count"],
        },
        "files_verified": files_verified,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description="Graphify-compatible local repo knowledge graph CLI")
    parser.add_argument("--root", default=".", help="Repository root directory")
    parser.add_argument("--out-dir", default=None, help="Output directory for graphify-out artifacts")
    parser.add_argument("--query", default=None, help="Search nodes and edges matching symbol/module")
    parser.add_argument("--blast-radius", default=None, help="Compute reverse-dependency blast radius")
    parser.add_argument("--max-depth", type=int, default=3, help="Max BFS depth for blast-radius")
    parser.add_argument("--demo", action="store_true", help="Run deterministic temp-dir self-check")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = _parse_args(argv)
    root = Path(args.root).resolve()

    if args.demo:
        result = run_demo(root)
        print(json.dumps(result, indent=2) if args.json else f"Graphify demo: {result['verdict']}")
        return 0 if result["verdict"] == "PASS" else 1

    graph = build_repo_graph(root)
    payload: dict[str, Any] = {"stats": graph["stats"], "schema_version": graph["schema_version"]}
    if args.out_dir:
        payload["written"] = write_graphify_outputs(graph, Path(args.out_dir))
    if args.query:
        payload["query_result"] = query_graph(graph, args.query)
    if args.blast_radius:
        payload["blast_radius"] = compute_blast_radius(graph, args.blast_radius, max_depth=args.max_depth)

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(render_graph_report(graph))
    return 0


if __name__ == "__main__":
    sys.exit(main())
