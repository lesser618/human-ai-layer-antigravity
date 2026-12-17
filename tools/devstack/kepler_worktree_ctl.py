"""GitKraken Kepler + Antigravity (agy) Worktree & Agent-Config Controller.

100% Python 3.11+ standard library. Provides:
1. Deterministic wave worktree & branch planning (`plan_wave_worktrees`) with
   disjoint `owns_paths` enforcement and exact `git worktree` / `agy` commands.
2. `.agents/` and `AGENTS.md` schema linting (`lint_agent_configs`) verifying
   FW-T1/FW-T2/FW-T3 firewall tiers, 3-tier autonomy, <=200-word compact rules,
   and agent role frontmatter.
3. Safe dry-run and real-temp-git-repo worktree lifecycle verification (`--demo`)
   with Windows-safe `contextlib.closing(sqlite3.connect(...))` WAL audit logging.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_COMPACT_RULE_RE = re.compile(
    r"(?:<=\s*200\s*w\b|<=\s*200\s*-?\s*words?\b|200\s*-?\s*word\s+budget)",
    re.IGNORECASE,
)
_REQUIRED_FIREWALL_TIERS = ("FW-T1", "FW-T2", "FW-T3")
_REQUIRED_AUTONOMY_TIERS = ("Tier 0", "Tier 1", "Tier 2")
_REQUIRED_CORE_AGENTS = ("builder", "qc-auditor", "shadow-partner")
_REQUIRED_AGENT_FRONTMATTER = ("name", "model", "role", "autonomy_tier", "firewall_scope")
_ALLOWED_MODELS = frozenset({"pro", "flash"})
_ALLOWED_AUTONOMY = frozenset({"0", "1", "2"})
_ALLOWED_FIREWALLS = frozenset({"FW-T1", "FW-T2", "FW-T3"})
_DEFAULT_MODEL_BY_AGENT = {
    "builder": "flash",
    "qc-auditor": "pro",
    "shadow-partner": "pro",
}


class OwnershipCollisionError(ValueError):
    """Raised in strict mode when parallel wave tasks have overlapping owns_paths."""


def _sanitize_slug(raw: str) -> str:
    cleaned = _SLUG_RE.sub("-", raw.strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned


def _normalize_repo_path(raw_path: str) -> tuple[str | None, str | None]:
    """Normalize a repo-relative POSIX path and reject unsafe/FW-T3 paths."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, "Path must be a non-empty string"

    candidate = raw_path.strip().replace("\\", "/")
    if candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate):
        return None, f"Absolute path disallowed: {raw_path!r}"

    posix = PurePosixPath(candidate)
    parts = [p for p in posix.parts if p not in ("", ".")]
    if not parts:
        return None, f"Root/empty path disallowed: {raw_path!r}"
    if any(p == ".." for p in parts):
        return None, f"Path traversal disallowed: {raw_path!r}"
    if parts[0] == ".git":
        return None, f"Direct .git ownership disallowed: {raw_path!r}"

    norm = "/".join(parts)
    lower = norm.lower()
    if lower.endswith("vault.db") or "fw-t3" in lower:
        return None, f"FW-T3 sensitive path disallowed in worktree plan: {raw_path!r}"
    return norm, None


def _paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if two normalized repo-relative paths are identical or nested."""
    if path_a == path_b:
        return True
    return path_a.startswith(path_b + "/") or path_b.startswith(path_a + "/")


def plan_wave_worktrees(
    tasks: Sequence[dict[str, Any]],
    *,
    worktree_root: str = ".shadow/worktrees",
    base_ref: str = "main",
    branch_prefix: str = "feat",
    strict: bool = False,
) -> dict[str, Any]:
    """Build a deterministic Kepler + Antigravity worktree plan for a parallel wave.

    Verifies disjoint `owns_paths` across all tasks and rejects any exact or
    nested file-ownership collision before emitting git worktree commands.
    """
    errors: list[str] = []
    collisions: list[dict[str, Any]] = []

    if not isinstance(tasks, Sequence) or isinstance(tasks, (str, bytes)) or not tasks:
        return {
            "ok": False,
            "errors": ["tasks must be a non-empty sequence of task objects"],
            "collisions": [],
            "plans": [],
        }

    norm_root, root_err = _normalize_repo_path(worktree_root)
    if root_err or norm_root is None:
        return {
            "ok": False,
            "errors": [f"Invalid worktree_root: {root_err}"],
            "collisions": [],
            "plans": [],
        }

    normalized_tasks: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()

    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            errors.append(f"Task at index {idx} must be a dict")
            continue

        raw_id = str(task.get("task_id") or task.get("slug") or "").strip()
        slug = _sanitize_slug(raw_id)
        if not slug:
            errors.append(f"Task at index {idx} has missing or invalid task_id/slug")
            continue
        if slug in seen_slugs:
            errors.append(f"Duplicate task slug detected: {slug!r}")
            continue
        seen_slugs.add(slug)

        agent = str(task.get("agent") or "builder").strip() or "builder"
        model = str(task.get("model") or _DEFAULT_MODEL_BY_AGENT.get(agent, "flash")).strip()
        if model not in _ALLOWED_MODELS:
            errors.append(f"Task {slug!r}: invalid model {model!r} (expected one of {sorted(_ALLOWED_MODELS)})")

        owns_raw = task.get("owns_paths")
        if not isinstance(owns_raw, list) or not owns_raw:
            errors.append(f"Task {slug!r}: owns_paths must be a non-empty list of paths")
            continue

        norm_paths: list[str] = []
        for p in owns_raw:
            norm_p, p_err = _normalize_repo_path(p)
            if p_err or norm_p is None:
                errors.append(f"Task {slug!r}: {p_err}")
                continue
            if norm_p not in norm_paths:
                norm_paths.append(norm_p)
        norm_paths.sort()

        # Check for internal redundant/nested paths within the same task
        branch = str(task.get("branch") or f"{branch_prefix}/{slug}").strip()
        if branch in {"main", "master"}:
            errors.append(f"Task {slug!r}: direct branch {branch!r} is prohibited (Tier 2 HITL gate)")

        normalized_tasks.append(
            {
                "task_id": raw_id,
                "slug": slug,
                "agent": agent,
                "model": model,
                "branch": branch,
                "owns_paths": norm_paths,
                "objective": str(task.get("objective") or f"Execute {slug}").strip(),
            }
        )

    # Sort deterministically by slug so output is invariant to input ordering.
    normalized_tasks.sort(key=lambda item: item["slug"])

    # Pairwise disjoint owns_paths verification across all parallel agents.
    for i in range(len(normalized_tasks)):
        task_a = normalized_tasks[i]
        for j in range(i + 1, len(normalized_tasks)):
            task_b = normalized_tasks[j]
            for path_a in task_a["owns_paths"]:
                for path_b in task_b["owns_paths"]:
                    if _paths_overlap(path_a, path_b):
                        collision = {
                            "task_a": task_a["slug"],
                            "agent_a": task_a["agent"],
                            "path_a": path_a,
                            "task_b": task_b["slug"],
                            "agent_b": task_b["agent"],
                            "path_b": path_b,
                        }
                        collisions.append(collision)
                        errors.append(
                            f"File-ownership collision between {task_a['slug']!r} ({path_a}) "
                            f"and {task_b['slug']!r} ({path_b})"
                        )

    if collisions or errors:
        if strict and collisions:
            raise OwnershipCollisionError(errors[0])
        return {
            "ok": False,
            "base_ref": base_ref,
            "worktree_root": norm_root,
            "errors": errors,
            "collisions": collisions,
            "plans": [],
        }

    plans: list[dict[str, Any]] = []
    for item in normalized_tasks:
        wt_path = f"{norm_root}/{item['slug']}"
        add_cmd = ["git", "worktree", "add", wt_path, "-b", item["branch"], base_ref]
        remove_cmd = ["git", "worktree", "remove", "--force", wt_path]
        branch_del_cmd = ["git", "branch", "-D", item["branch"]]
        agy_cmd = [
            "agy",
            "run",
            "--agent",
            item["agent"],
            "--model",
            item["model"],
            "--cwd",
            wt_path,
            "--prompt",
            item["objective"],
        ]
        plans.append(
            {
                "task_id": item["task_id"],
                "slug": item["slug"],
                "agent": item["agent"],
                "model": item["model"],
                "branch": item["branch"],
                "worktree_path": wt_path,
                "owns_paths": item["owns_paths"],
                "git_add_cmd": add_cmd,
                "git_add_shell": shlex.join(add_cmd),
                "git_remove_cmd": remove_cmd,
                "git_remove_shell": shlex.join(remove_cmd),
                "git_branch_delete_cmd": branch_del_cmd,
                "agy_cmd": agy_cmd,
                "agy_shell": shlex.join(agy_cmd),
                "kepler_manifest": {
                    "isolation": "git_worktree",
                    "merge_policy": "tier2_hitl_required",
                    "firewall_scope": "FW-T1",
                },
            }
        )

    return {
        "ok": True,
        "base_ref": base_ref,
        "worktree_root": norm_root,
        "task_count": len(plans),
        "errors": [],
        "collisions": [],
        "plans": plans,
    }


def _parse_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    """Parse minimal YAML frontmatter delimited by leading/closing '---'."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, text

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        meta[key.strip()] = value.strip().strip('"').strip("'")

    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def lint_agent_configs(
    root_dir: Path | str,
    *,
    max_agent_words: int = 200,
    max_constitution_words: int = 600,
) -> dict[str, Any]:
    """Lint `AGENTS.md` and `.agents/` role/skill files against Revision 2.0 schema."""
    root = Path(root_dir).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    constitution_path = root / "AGENTS.md"
    constitution_info: dict[str, Any] = {
        "path": "AGENTS.md",
        "exists": constitution_path.is_file(),
        "word_count": 0,
        "within_200w_target": False,
        "has_compact_rule": False,
        "missing_firewall_tiers": [],
        "missing_autonomy_tiers": [],
    }

    if not constitution_path.is_file():
        errors.append("Missing root AGENTS.md constitution file")
    else:
        text = constitution_path.read_text(encoding="utf-8")
        wc = _word_count(text)
        constitution_info["word_count"] = wc
        constitution_info["within_200w_target"] = wc <= 200

        missing_fw = [tier for tier in _REQUIRED_FIREWALL_TIERS if tier not in text]
        constitution_info["missing_firewall_tiers"] = missing_fw
        if missing_fw:
            errors.append(f"AGENTS.md missing required firewall tiers: {', '.join(missing_fw)}")

        missing_aut = [tier for tier in _REQUIRED_AUTONOMY_TIERS if tier not in text]
        constitution_info["missing_autonomy_tiers"] = missing_aut
        if missing_aut:
            errors.append(f"AGENTS.md missing required 3-tier autonomy sections: {', '.join(missing_aut)}")

        has_compact = bool(_COMPACT_RULE_RE.search(text))
        constitution_info["has_compact_rule"] = has_compact
        if not has_compact:
            errors.append("AGENTS.md missing <=200-word compact budget rule declaration")

        if wc > max_constitution_words:
            errors.append(
                f"AGENTS.md exceeds compact ceiling ({wc} words > {max_constitution_words} max)"
            )
        elif wc > 200:
            warnings.append(
                f"AGENTS.md is {wc} words (exceeds 200-word always-on target; keep runtime prompt slice <=200w)"
            )

    agents_dir = root / ".agents" / "agents"
    agent_reports: list[dict[str, Any]] = []
    found_agent_names: set[str] = set()

    if not agents_dir.is_dir():
        errors.append("Missing .agents/agents/ directory")
    else:
        md_files = sorted(agents_dir.glob("*.md"))
        if not md_files:
            errors.append(".agents/agents/ contains no agent role .md files")

        for md_file in md_files:
            rel = str(md_file.relative_to(root)).replace("\\", "/")
            raw = md_file.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            wc = _word_count(raw)
            file_errors: list[str] = []

            if meta is None:
                file_errors.append(f"{rel}: missing valid YAML frontmatter")
            else:
                for key in _REQUIRED_AGENT_FRONTMATTER:
                    if not meta.get(key):
                        file_errors.append(f"{rel}: missing frontmatter key {key!r}")
                name_val = meta.get("name", "")
                if name_val:
                    found_agent_names.add(name_val)
                    if name_val != md_file.stem:
                        file_errors.append(
                            f"{rel}: frontmatter name {name_val!r} does not match filename stem {md_file.stem!r}"
                        )
                model_val = meta.get("model", "")
                if model_val and model_val not in _ALLOWED_MODELS:
                    file_errors.append(f"{rel}: invalid model {model_val!r}")
                aut_val = meta.get("autonomy_tier", "")
                if aut_val and aut_val not in _ALLOWED_AUTONOMY:
                    file_errors.append(f"{rel}: invalid autonomy_tier {aut_val!r}")
                fw_val = meta.get("firewall_scope", "")
                if fw_val and fw_val not in _ALLOWED_FIREWALLS:
                    file_errors.append(f"{rel}: invalid firewall_scope {fw_val!r}")

            if not body:
                file_errors.append(f"{rel}: empty agent role body")
            if wc > max_agent_words:
                file_errors.append(
                    f"{rel}: exceeds compact agent limit ({wc} words > {max_agent_words})"
                )

            errors.extend(file_errors)
            agent_reports.append(
                {
                    "path": rel,
                    "name": (meta or {}).get("name"),
                    "model": (meta or {}).get("model"),
                    "autonomy_tier": (meta or {}).get("autonomy_tier"),
                    "firewall_scope": (meta or {}).get("firewall_scope"),
                    "word_count": wc,
                    "ok": not file_errors,
                    "errors": file_errors,
                }
            )

        missing_roles = [r for r in _REQUIRED_CORE_AGENTS if r not in found_agent_names]
        if missing_roles:
            errors.append(f"Missing required core agent roles in .agents/agents/: {', '.join(missing_roles)}")

    skills_dir = root / ".agents" / "skills"
    skill_reports: list[dict[str, Any]] = []
    if skills_dir.is_dir():
        for md_file in sorted(skills_dir.glob("*.md")):
            rel = str(md_file.relative_to(root)).replace("\\", "/")
            raw = md_file.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            wc = _word_count(raw)
            s_errors: list[str] = []
            if meta is None:
                s_errors.append(f"{rel}: missing valid YAML frontmatter")
            else:
                for key in ("name", "description"):
                    if not meta.get(key):
                        s_errors.append(f"{rel}: missing frontmatter key {key!r}")
            if not body:
                s_errors.append(f"{rel}: empty skill body")
            if wc > max_agent_words:
                s_errors.append(f"{rel}: exceeds compact skill limit ({wc} words > {max_agent_words})")
            errors.extend(s_errors)
            skill_reports.append(
                {
                    "path": rel,
                    "name": (meta or {}).get("name"),
                    "word_count": wc,
                    "ok": not s_errors,
                    "errors": s_errors,
                }
            )

    return {
        "ok": not errors,
        "root": str(root),
        "errors": errors,
        "warnings": warnings,
        "constitution": constitution_info,
        "agents": agent_reports,
        "skills": skill_reports,
    }


def _record_worktree_event(db_path: Path | None, slug: str, branch: str, phase: str, detail: str) -> None:
    """Append a worktree lifecycle event using Windows-safe contextlib.closing(sqlite3.connect(...))."""
    if db_path is None:
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS worktree_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                slug TEXT NOT NULL,
                branch TEXT NOT NULL,
                phase TEXT NOT NULL,
                detail TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO worktree_events (ts, slug, branch, phase, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), slug, branch, phase, detail),
        )
        conn.commit()


def _run_git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(args),
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


def _default_demo_tasks() -> list[dict[str, Any]]:
    return [
        {
            "task_id": "wave-alpha-reflex",
            "agent": "builder",
            "owns_paths": ["modules/reflex_alpha.py", "tests/test_reflex_alpha.py"],
            "objective": "Build isolated reflex alpha module",
        },
        {
            "task_id": "wave-beta-audit",
            "agent": "qc-auditor",
            "owns_paths": ["modules/audit_beta.py", "tests/test_audit_beta.py"],
            "objective": "Verify isolated audit beta module",
        },
    ]


def verify_worktree_lifecycle(
    tasks: Sequence[dict[str, Any]] | None = None,
    *,
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Verify full git worktree creation, clean status, and teardown in a temp git repo."""
    wave_tasks = list(tasks) if tasks is not None else _default_demo_tasks()
    plan_result = plan_wave_worktrees(wave_tasks)
    if not plan_result["ok"]:
        return {
            "ok": False,
            "dry_run": dry_run,
            "stage": "plan",
            "plan": plan_result,
            "verified_worktrees": [],
            "teardown_clean": False,
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "stage": "dry_run_plan_only",
            "plan": plan_result,
            "verified_worktrees": [p["slug"] for p in plan_result["plans"]],
            "teardown_clean": True,
        }

    verified: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="kepler_wt_demo_") as tmp_dir:
        repo_dir = Path(tmp_dir) / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        audit_db = db_path if db_path is not None else (Path(tmp_dir) / "worktree_audit.db")

        _run_git(["git", "init", "-b", "main"], cwd=repo_dir)
        _run_git(["git", "config", "user.email", "kepler-demo@localhost"], cwd=repo_dir)
        _run_git(["git", "config", "user.name", "Kepler Worktree Demo"], cwd=repo_dir)
        (repo_dir / "README.md").write_text("# Kepler Temp Demo Repo\n", encoding="utf-8")
        _run_git(["git", "add", "README.md"], cwd=repo_dir)
        _run_git(["git", "commit", "-m", "chore: init temp repo"], cwd=repo_dir)

        created_plans: list[dict[str, Any]] = []
        try:
            for item in plan_result["plans"]:
                _record_worktree_event(audit_db, item["slug"], item["branch"], "planned", item["git_add_shell"])
                _run_git(item["git_add_cmd"], cwd=repo_dir)
                created_plans.append(item)
                _record_worktree_event(audit_db, item["slug"], item["branch"], "created", item["worktree_path"])

                wt_dir = repo_dir / item["worktree_path"]
                status_out = _run_git(["git", "status", "--porcelain"], cwd=wt_dir).stdout.strip()
                branch_out = _run_git(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=wt_dir).stdout.strip()
                clean = status_out == ""
                branch_ok = branch_out == item["branch"]
                if not clean or not branch_ok:
                    raise RuntimeError(
                        f"Worktree {item['slug']} verification failed (clean={clean}, branch={branch_out!r})"
                    )
                _record_worktree_event(audit_db, item["slug"], item["branch"], "verified", "clean_status")
                verified.append(
                    {
                        "slug": item["slug"],
                        "branch": branch_out,
                        "worktree_path": item["worktree_path"],
                        "clean_status": clean,
                    }
                )

            wt_list = _run_git(["git", "worktree", "list", "--porcelain"], cwd=repo_dir).stdout
            active_count = sum(1 for line in wt_list.splitlines() if line.startswith("worktree "))
            if active_count != 1 + len(created_plans):
                raise RuntimeError(
                    f"Expected {1 + len(created_plans)} worktrees during active phase, got {active_count}"
                )
        finally:
            for item in reversed(created_plans):
                _run_git(item["git_remove_cmd"], cwd=repo_dir)
                _run_git(item["git_branch_delete_cmd"], cwd=repo_dir)
                _record_worktree_event(audit_db, item["slug"], item["branch"], "removed", item["worktree_path"])
            _run_git(["git", "worktree", "prune"], cwd=repo_dir)

        post_list = _run_git(["git", "worktree", "list", "--porcelain"], cwd=repo_dir).stdout
        remaining_count = sum(1 for line in post_list.splitlines() if line.startswith("worktree "))
        teardown_clean = remaining_count == 1

        with contextlib.closing(sqlite3.connect(str(audit_db))) as conn:
            event_count = int(conn.execute("SELECT COUNT(*) FROM worktree_events").fetchone()[0])

    return {
        "ok": teardown_clean and len(verified) == len(plan_result["plans"]),
        "dry_run": False,
        "stage": "completed",
        "worktree_count": len(verified),
        "verified_worktrees": verified,
        "teardown_clean": teardown_clean,
        "audit_events_recorded": event_count,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GitKraken Kepler + Antigravity (agy) Worktree & Agent-Config Controller"
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Initialize a temp git repo, create 2 isolated worktrees, verify clean status, and tear down",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repository root for linting (default: cwd)",
    )

    subparsers = parser.add_subparsers(dest="command")

    p_lint = subparsers.add_parser("lint", help="Lint AGENTS.md and .agents/ schema")
    p_lint.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root")

    p_plan = subparsers.add_parser("plan", help="Generate deterministic worktree plan from JSON tasks")
    p_plan.add_argument("--tasks", required=True, help="Path to JSON array of tasks (or '-' for stdin)")
    p_plan.add_argument("--base-ref", default="main", help="Base git ref (default: main)")

    p_verify = subparsers.add_parser("verify", help="Run dry-run or live temp-repo worktree lifecycle verifier")
    p_verify.add_argument("--dry-run", action="store_true", help="Plan only without creating a temp git repo")

    args = parser.parse_args(argv)

    if args.demo:
        lifecycle = verify_worktree_lifecycle(dry_run=False)
        payload: dict[str, Any] = {"lifecycle": lifecycle}
        if (args.root.resolve() / "AGENTS.md").is_file():
            lint_res = lint_agent_configs(args.root.resolve())
            payload["lint"] = lint_res
            ok = bool(lifecycle["ok"] and lint_res["ok"])
        else:
            ok = bool(lifecycle["ok"])
        payload["ok"] = ok
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0 if ok else 1

    if args.command == "lint":
        result = lint_agent_configs(args.root.resolve())
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1

    if args.command == "plan":
        raw = sys.stdin.read() if args.tasks == "-" else Path(args.tasks).read_text(encoding="utf-8")
        tasks = json.loads(raw)
        result = plan_wave_worktrees(tasks, base_ref=args.base_ref)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1

    if args.command == "verify":
        result = verify_worktree_lifecycle(dry_run=args.dry_run)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
