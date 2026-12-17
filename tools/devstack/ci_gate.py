#!/usr/bin/env python3
"""Unified 7-Stack CI Gate for human-ai-layer (mstack 4-state verdict).

Runs:
  1. unittest (astack TDD verification)
  2. dev_stack_unslop.py on src/human_ai_layer (astack/pstack code hygiene)
  3. graphify_repo_map.py build -> graphify-out/ (Graphify AST/semantic graph)
  4. kepler_worktree_ctl.py lint (Kepler + AGENTS.md + .agents/ schema)
  5. doia_brief_validator.py --demo (DoIA v0.4.0 council & brief gate)
  6. safo_board_router.py --demo + board.yaml/agents.yaml presence (SAFO)
  7. Repo hygiene gate: zero third-party deps in pyproject.toml, SQLite
     contextlib.closing compliance, and zero hardcoded secrets.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

_SECRET_RE = re.compile(
    r"(AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{20,}|ghp_[0-9A-Za-z]{20,})"
)


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, combined


def _check_repo_hygiene(root: Path) -> tuple[str, dict[str, Any]]:
    issues: list[str] = []
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    if "dependencies = []" not in pyproject:
        issues.append("pyproject.toml must keep dependencies = [] for Windows ARM64 stdlib-only core")

    for required in ("AGENTS.md", "board.yaml", "agents.yaml", "KEPLER_HANDOFF.md", "ANTIGRAVITY_HANDOFF.md", ".agent/rules/00-human-ai-layer.md"):
        if not (root / required).is_file():
            issues.append(f"missing required governance file: {required}")

    src_dir = root / "src" / "human_ai_layer"
    py_files = sorted(src_dir.rglob("*.py"))
    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if "sqlite3.connect(" in text and "contextlib" not in text and "closing(" not in text:
            issues.append(f"{py_file.relative_to(root)}: sqlite3.connect without closing()")
        if _SECRET_RE.search(text):
            issues.append(f"{py_file.relative_to(root)}: potential secret literal found")

    verdict = "PASS" if not issues else "FAIL"
    return verdict, {"checked_src_files": len(py_files), "issues": issues}


def run_all(root: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    py = sys.executable
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src") + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )

    stages: list[dict[str, Any]] = []

    def _stage(name: str, cmd: list[str]) -> None:
        st = time.perf_counter()
        rc, out = _run(cmd, cwd=root, env=env)
        stages.append(
            {
                "stage": name,
                "verdict": "PASS" if rc == 0 else "FAIL",
                "exit_code": rc,
                "duration_ms": round((time.perf_counter() - st) * 1000.0, 1),
                "tail": out.splitlines()[-4:] if out else [],
            }
        )

    _stage("unittest_tdd", [py, "-m", "unittest", "discover", "-s", "tests", "-q"])
    _stage(
        "astack_unslop",
        [
            py,
            "tools/devstack/dev_stack_unslop.py",
            "--scan",
            "src/human_ai_layer",
            "--min-score",
            "80",
            "--strict",
            "--json",
        ],
    )
    _stage(
        "graphify_repo_map",
        [
            py,
            "tools/devstack/graphify_repo_map.py",
            "--root",
            ".",
            "--out-dir",
            "graphify-out",
            "--json",
        ],
    )
    _stage(
        "kepler_schema_lint",
        [py, "tools/devstack/kepler_worktree_ctl.py", "--root", ".", "lint"],
    )
    _stage(
        "doia_brief_validator",
        [py, "tools/devstack/doia_brief_validator.py", "--demo", "--json"],
    )
    _stage(
        "safo_board_router",
        [py, "tools/devstack/safo_board_router.py", "--demo", "--json"],
    )

    st = time.perf_counter()
    hygiene_verdict, hygiene_detail = _check_repo_hygiene(root)
    stages.append(
        {
            "stage": "repo_hygiene_and_privacy",
            "verdict": hygiene_verdict,
            "exit_code": 0 if hygiene_verdict == "PASS" else 1,
            "duration_ms": round((time.perf_counter() - st) * 1000.0, 1),
            "detail": hygiene_detail,
        }
    )

    overall = "PASS" if all(s["verdict"] == "PASS" for s in stages) else "FAIL"
    return {
        "verdict": overall,
        "stages_passed": sum(1 for s in stages if s["verdict"] == "PASS"),
        "stages_total": len(stages),
        "total_duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "stages": stages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run full 7-stack CI gate for human-ai-layer.")
    parser.add_argument("--root", default=".", help="Repository root.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on FAIL.")
    args = parser.parse_args(argv)

    result = run_all(Path(args.root).resolve())
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"[7-STACK CI] {result['verdict']} "
            f"({result['stages_passed']}/{result['stages_total']} stages, "
            f"{result['total_duration_ms']}ms)"
        )
        for s in result["stages"]:
            print(f"  - {s['stage']}: {s['verdict']} ({s['duration_ms']}ms)")
    return 0 if (result["verdict"] == "PASS" or not args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
