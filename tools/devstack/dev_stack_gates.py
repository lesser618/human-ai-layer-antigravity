#!/usr/bin/env python3
"""Dev-Stack Gates Engine (Wave 17B) — Unified Deterministic Engineering Gate Runner.

Synthesizes the core verification disciplines of:
  - pstack (backnotprop/pstack): AI-slop & prose/code hygiene filtering
  - gstack (garrytan/gstack): /careful & /guard destructive-command boundary scanner + /gstack-ship evidence receipt
  - mstack (manjunani/mstack): strict 4-state gate contract (PASS | FAIL | NOT_VERIFIED | BLOCKED) & safe_delete_plan
  - astack (vahaah/astack, ADWilkinson/astack): root-cause format enforcement, unslop checks & TDD slice validation

Strict invariants:
  - 100% Python 3.11+ standard library only, zero external packages, zero cloud tokens.
  - Never touches .shadow/vault.db (FW-T3). # scanner:ignore
  - Deterministic SHA-256 evidence sealing (excludes wall-clock timing).
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Sequence

SCHEMA_VERSION = "dev_stack_gates.v1.0"

DEFAULT_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "__pycache__",
        ".shadow",
        ".venv",
        "venv",
        "node_modules",
        "build",
        "dist",
        ".pytest_cache",
        ".mypy_cache",
    }
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".so",
        ".dll",
        ".exe",
        ".bin",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".wal",
        ".shm",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".whl",
        ".egg",
    }
)

# ---------------------------------------------------------------------------
# 1. mstack 4-State Gate Contract
# ---------------------------------------------------------------------------


class GateState(str, Enum):
    """Strict 4-state mstack gate outcome.

    Invariant: NOT_VERIFIED NEVER counts as PASS.
    """

    PASS = "PASS"
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT_VERIFIED"
    BLOCKED = "BLOCKED"


@dataclasses.dataclass(frozen=True)
class GateResult:
    """Standardized output contract for every dev-stack gate."""

    gate_id: str
    stack_origin: str
    state: GateState
    summary: str
    evidence: dict[str, Any]
    elapsed_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.state, GateState):
            raise ValueError(
                f"GateResult.state must be a GateState enum member, got {self.state!r}"
            )
        if not self.gate_id or not self.gate_id.strip():
            raise ValueError("GateResult.gate_id must be non-empty")
        if not self.stack_origin or not self.stack_origin.strip():
            raise ValueError("GateResult.stack_origin must be non-empty")
        if self.elapsed_ms < 0:
            raise ValueError("GateResult.elapsed_ms must be non-negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "stack_origin": self.stack_origin,
            "state": self.state.value,
            "summary": self.summary,
            "evidence": self.evidence,
            "elapsed_ms": round(self.elapsed_ms, 3),
        }

    def canonical_dict(self) -> dict[str, Any]:
        """Deterministic representation omitting volatile wall-clock timing."""
        return {
            "gate_id": self.gate_id,
            "stack_origin": self.stack_origin,
            "state": self.state.value,
            "summary": self.summary,
            "evidence": self.evidence,
        }


def count_gate_states(results: Sequence[GateResult]) -> dict[str, int]:
    """Return exact counts for all four GateState buckets."""
    counts = {state.value: 0 for state in GateState}
    for result in results:
        counts[result.state.value] += 1
    return counts


def overall_passed(results: Sequence[GateResult]) -> bool:
    """Enforce mstack invariant: overall_passed is True iff >=1 gate ran and ALL are PASS.

    NOT_VERIFIED, FAIL, and BLOCKED never count as PASS.
    """
    return bool(results) and all(r.state is GateState.PASS for r in results)


def aggregate_gate_state(results: Sequence[GateResult]) -> GateState:
    """Compute strict worst-case aggregate GateState across executed gates."""
    if not results:
        return GateState.NOT_VERIFIED
    states = {r.state for r in results}
    if GateState.BLOCKED in states:
        return GateState.BLOCKED
    if GateState.FAIL in states:
        return GateState.FAIL
    if GateState.NOT_VERIFIED in states:
        return GateState.NOT_VERIFIED
    return GateState.PASS


# ---------------------------------------------------------------------------
# 2. gstack /careful & /guard Destructive-Command & Boundary Scanner
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class GuardRule:
    rule_id: str
    pattern: re.Pattern[str]
    severity: str
    reason: str
    safe_alternative: str


GUARD_RULES: tuple[GuardRule, ...] = (
    GuardRule(
        rule_id="GSTACK_RM_RF_ROOT",
        pattern=re.compile(
            r"\brm\s+(?:-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*|--recursive\s+--force|--force\s+--recursive)\s+(?:/(?=$|\s|;|&&|\|)|/\*|\.(?=$|\s|;|&&|\|)|~(?=$|\s|;|&&|\|)|--no-preserve-root)"
        ),
        severity="CRITICAL",
        reason="Destructive recursive deletion targeting root, home, or current working directory.",
        safe_alternative="Use dev_stack_gates.safe_delete_plan(paths, root) to inspect reverse references and move specific files to reversible trash.",
    ),
    GuardRule(
        rule_id="GSTACK_GIT_FORCE_PUSH",
        pattern=re.compile(r"\bgit\s+push\b[^\n]*(?:\s-f\b|\s--force\b(?!-with-lease))"),
        severity="HIGH",
        reason="Force-pushing rewrites shared remote history and can destroy teammate commits.",
        safe_alternative="Push to a feature branch or use `git push --force-with-lease` after verifying remote refs.",
    ),
    GuardRule(
        rule_id="GSTACK_GIT_RESET_HARD",
        pattern=re.compile(r"\bgit\s+reset\s+--hard\b"),
        severity="HIGH",
        reason="`git reset --hard` permanently discards uncommitted working tree and index changes.",
        safe_alternative="Run `git stash push -u` or `git diff > backup.patch` before resetting, or use `git reset --soft`.",
    ),
    GuardRule(
        rule_id="GSTACK_SQL_DROP_TABLE",
        pattern=re.compile(r"\bDROP\s+(?:TABLE|DATABASE|SCHEMA)\b", re.IGNORECASE),
        severity="CRITICAL",
        reason="Destructive SQL DDL operation drops schema objects and all contained rows.",
        safe_alternative="Create a verified backup snapshot first and run a reversible migration plan with HITL approval.",
    ),
    GuardRule(
        rule_id="GSTACK_SQL_TRUNCATE",
        pattern=re.compile(r"\bTRUNCATE(?:\s+TABLE)?\b", re.IGNORECASE),
        severity="CRITICAL",
        reason="`TRUNCATE` wipes table data immediately and often bypasses row-level undo logs.",
        safe_alternative="Export rows to a timestamped backup archive and use a scoped, transactional DELETE inside a verified migration.",
    ),
    GuardRule(
        rule_id="GSTACK_FW_T3_VAULT_ACCESS",
        pattern=re.compile(r"(?:\.shadow[/\\])?vault\.db\b", re.IGNORECASE),  # scanner:ignore
        severity="CRITICAL",
        reason="FW-T3 Hard Context Firewall violation: accessing or modifying .shadow/vault.db is strictly prohibited.",  # scanner:ignore
        safe_alternative="Operate exclusively on local non-vault artifacts (e.g., .shadow/research.db) and never touch Tier-3 vault storage.",
    ),
    GuardRule(
        rule_id="GSTACK_CLOUD_ENDPOINT",
        pattern=re.compile(
            r"(?:https?://)?(?:api\.openai\.com|api\.anthropic\.com|generativelanguage\.googleapis\.com|hooks\.slack\.com|[a-z0-9.-]+\.amazonaws\.com|storage\.googleapis\.com|[a-z0-9.-]+\.azure\.com)\b",  # scanner:ignore
            re.IGNORECASE,
        ),
        severity="HIGH",
        reason="Local-first boundary violation: outbound cloud API/storage endpoint detected.",
        safe_alternative="Route inference and storage strictly to local-first endpoints (e.g., local Ollama adapter or local SQLite WAL).",
    ),
)


def guard_command_check(command_or_patch: str) -> GateResult:
    """Scan a shell command or diff patch against gstack /careful & /guard rules."""
    t0 = time.perf_counter()
    if not isinstance(command_or_patch, str) or not command_or_patch.strip():
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="gstack.guard_command",
            stack_origin="gstack",
            state=GateState.NOT_VERIFIED,
            summary="Empty command or patch supplied; cannot verify safety.",
            evidence={"matches": [], "command_length": 0},
            elapsed_ms=elapsed,
        )

    matches: list[dict[str, str]] = []
    for rule in GUARD_RULES:
        for m in rule.pattern.finditer(command_or_patch):
            matches.append(
                {
                    "rule_id": rule.rule_id,
                    "severity": rule.severity,
                    "matched_text": m.group(0),
                    "reason": rule.reason,
                    "safe_alternative": rule.safe_alternative,
                }
            )

    elapsed = (time.perf_counter() - t0) * 1000.0
    if matches:
        rule_ids = sorted({item["rule_id"] for item in matches})
        return GateResult(
            gate_id="gstack.guard_command",
            stack_origin="gstack",
            state=GateState.BLOCKED,
            summary=f"Blocked by gstack /guard: matched {', '.join(rule_ids)}.",
            evidence={
                "matches": matches,
                "matched_rules": rule_ids,
                "safe_alternatives": list(
                    dict.fromkeys(item["safe_alternative"] for item in matches)
                ),
            },
            elapsed_ms=elapsed,
        )

    return GateResult(
        gate_id="gstack.guard_command",
        stack_origin="gstack",
        state=GateState.PASS,
        summary="Command/patch passed gstack /careful & /guard boundary checks.",
        evidence={"matches": [], "matched_rules": []},
        elapsed_ms=elapsed,
    )


# ---------------------------------------------------------------------------
# 3. pstack + astack Unslop & Code/Prose Hygiene Gate
# ---------------------------------------------------------------------------

SLOP_IGNORE_MARKER = "slop:ignore"

AI_SLOP_PHRASES: tuple[str, ...] = (
    "delve into",  # slop:ignore
    "it is important to note",  # slop:ignore
    "in today's fast-paced",  # slop:ignore
    "synergistic",  # slop:ignore
    "holistic",  # slop:ignore
)

_SLOP_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(re.escape(phrase), re.IGNORECASE))
    for phrase in AI_SLOP_PHRASES
)

_STUB_PATTERN = re.compile(
    r"\b(?:TODO|FIXME|TBD)\b(?:\s*[:(\-])?",  # slop:ignore
)

_SUPPORTED_SLOP_EXTENSIONS: frozenset[str] = frozenset({".py", ".md"})


def _find_empty_except_swallowers(source: str, lines: list[str]) -> list[dict[str, Any]]:
    """Use Python AST to detect `except: pass` / `except Exception: pass` swallowers."""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        findings.append(
            {
                "kind": "SYNTAX_ERROR",
                "line": exc.lineno or 1,
                "detail": f"Could not parse Python AST: {exc.msg}",
            }
        )
        return findings

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            lineno = getattr(node, "lineno", 1)
            if 1 <= lineno <= len(lines) and SLOP_IGNORE_MARKER in lines[lineno - 1]:
                continue
            body = node.body
            is_empty_pass = len(body) == 1 and (
                isinstance(body[0], ast.Pass)
                or (
                    isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and body[0].value.value is Ellipsis
                )
            )
            if is_empty_pass:
                exc_type = ast.unparse(node.type) if node.type is not None else "bare except"
                findings.append(
                    {
                        "kind": "EMPTY_EXCEPT_SWALLOWER",
                        "line": lineno,
                        "detail": f"Empty exception swallower ({exc_type}: pass) hides failures silently.",
                    }
                )
    return findings


def _compute_comment_ratio(lines: list[str]) -> tuple[int, int, float]:
    """Count pure comment lines vs. code lines in a Python file."""
    comment_lines = 0
    code_lines = 0
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comment_lines += 1
        else:
            code_lines += 1
    ratio = (comment_lines / code_lines) if code_lines > 0 else 0.0
    return comment_lines, code_lines, ratio


def slop_scan_file(
    path: str | Path,
    *,
    max_comment_ratio: float = 0.75,
    min_code_lines_for_ratio: int = 10,
) -> GateResult:
    """Scan a single Python or Markdown file for AI filler clichés, empty excepts, stubs, and comment noise."""
    t0 = time.perf_counter()
    file_path = Path(path)
    if not file_path.is_file():
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="pstack_astack.slop_scan_file",
            stack_origin="pstack+astack",
            state=GateState.NOT_VERIFIED,
            summary=f"Target file not found: {file_path.name}",
            evidence={"file": file_path.name, "findings": []},
            elapsed_ms=elapsed,
        )

    suffix = file_path.suffix.lower()
    if suffix not in _SUPPORTED_SLOP_EXTENSIONS:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="pstack_astack.slop_scan_file",
            stack_origin="pstack+astack",
            state=GateState.NOT_VERIFIED,
            summary=f"Unsupported file type for slop scan: {file_path.suffix or '<none>'}",
            evidence={"file": file_path.name, "findings": []},
            elapsed_ms=elapsed,
        )

    text = file_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    findings: list[dict[str, Any]] = []

    for idx, line in enumerate(lines, start=1):
        if SLOP_IGNORE_MARKER in line:
            continue
        for phrase, pattern in _SLOP_PHRASE_PATTERNS:
            if pattern.search(line):
                findings.append(
                    {
                        "kind": "AI_SLOP_PHRASE",
                        "line": idx,
                        "detail": f"Detected AI filler cliché: '{phrase}'",
                    }
                )
        if suffix == ".md":
            if _STUB_PATTERN.search(line):
                findings.append(
                    {
                        "kind": "UNRESOLVED_STUB",
                        "line": idx,
                        "detail": "Unresolved TODO/FIXME/TBD stub in Markdown.",  # slop:ignore
                    }
                )
        elif suffix == ".py":
            # Check comments and plain stub markers on code lines
            hash_idx = line.find("#")
            check_segment = line[hash_idx:] if hash_idx != -1 else ""
            if check_segment and _STUB_PATTERN.search(check_segment):
                findings.append(
                    {
                        "kind": "UNRESOLVED_STUB",
                        "line": idx,
                        "detail": "Unresolved TODO/FIXME/TBD stub in Python comment.",  # slop:ignore
                    }
                )

    comment_ratio_info: dict[str, Any] = {}
    if suffix == ".py":
        findings.extend(_find_empty_except_swallowers(text, lines))
        comment_lines, code_lines, ratio = _compute_comment_ratio(lines)
        comment_ratio_info = {
            "comment_lines": comment_lines,
            "code_lines": code_lines,
            "comment_to_code_ratio": round(ratio, 3),
        }
        if code_lines >= min_code_lines_for_ratio and ratio > max_comment_ratio:
            findings.append(
                {
                    "kind": "NOISY_COMMENT_RATIO",
                    "line": 1,
                    "detail": (
                        f"Comment-to-code ratio {ratio:.2f} exceeds threshold "
                        f"{max_comment_ratio:.2f} ({comment_lines} comments / {code_lines} code lines)."
                    ),
                }
            )

    findings.sort(key=lambda item: (int(item["line"]), str(item["kind"]), str(item["detail"])))
    elapsed = (time.perf_counter() - t0) * 1000.0
    evidence: dict[str, Any] = {
        "file": file_path.name,
        "finding_count": len(findings),
        "findings": findings,
    }
    if comment_ratio_info:
        evidence["comment_metrics"] = comment_ratio_info

    if findings:
        return GateResult(
            gate_id="pstack_astack.slop_scan_file",
            stack_origin="pstack+astack",
            state=GateState.FAIL,
            summary=f"Slop scan failed on {file_path.name}: {len(findings)} hygiene issue(s).",
            evidence=evidence,
            elapsed_ms=elapsed,
        )

    return GateResult(
        gate_id="pstack_astack.slop_scan_file",
        stack_origin="pstack+astack",
        state=GateState.PASS,
        summary=f"Slop scan passed on {file_path.name} with 0 issues.",
        evidence=evidence,
        elapsed_ms=elapsed,
    )


def slop_scan_dir(
    root: str | Path,
    *,
    max_comment_ratio: float = 0.75,
    min_code_lines_for_ratio: int = 10,
    exclude_dirs: Iterable[str] | None = None,
    file_paths: Sequence[str | Path] | None = None,
) -> GateResult:
    """Scan a directory tree (or explicit subset of files) for pstack + astack slop & hygiene issues."""
    t0 = time.perf_counter()
    root_path = Path(root).resolve()
    if not root_path.exists():
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="pstack_astack.slop_scan_dir",
            stack_origin="pstack+astack",
            state=GateState.NOT_VERIFIED,
            summary=f"Directory does not exist: {root}",
            evidence={"files_scanned": 0, "total_findings": 0, "by_kind": {}, "flagged_files": []},
            elapsed_ms=elapsed,
        )

    skip_set = set(DEFAULT_SKIP_DIRS)
    if exclude_dirs:
        skip_set.update(exclude_dirs)

    targets: list[Path] = []
    if file_paths is not None:
        for p in file_paths:
            candidate = Path(p)
            if not candidate.is_absolute():
                candidate = root_path / candidate
            if candidate.is_file() and candidate.suffix.lower() in _SUPPORTED_SLOP_EXTENSIONS:
                targets.append(candidate.resolve())
        targets.sort()
    else:
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = sorted(d for d in dirnames if d not in skip_set)
            for fname in sorted(filenames):
                candidate = Path(dirpath) / fname
                if candidate.suffix.lower() in _SUPPORTED_SLOP_EXTENSIONS:
                    targets.append(candidate)

    if not targets:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="pstack_astack.slop_scan_dir",
            stack_origin="pstack+astack",
            state=GateState.NOT_VERIFIED,
            summary="No .py or .md files found to scan.",
            evidence={"files_scanned": 0, "total_findings": 0, "by_kind": {}, "flagged_files": []},
            elapsed_ms=elapsed,
        )

    by_kind: dict[str, int] = {}
    flagged_files: list[dict[str, Any]] = []
    total_findings = 0

    for target in targets:
        res = slop_scan_file(
            target,
            max_comment_ratio=max_comment_ratio,
            min_code_lines_for_ratio=min_code_lines_for_ratio,
        )
        file_findings = res.evidence.get("findings", [])
        if file_findings:
            total_findings += len(file_findings)
            for item in file_findings:
                kind = str(item["kind"])
                by_kind[kind] = by_kind.get(kind, 0) + 1
            try:
                rel_name = target.relative_to(root_path).as_posix()
            except ValueError:
                rel_name = target.name
            flagged_files.append(
                {
                    "file": rel_name,
                    "finding_count": len(file_findings),
                    "findings": file_findings[:20],
                }
            )

    elapsed = (time.perf_counter() - t0) * 1000.0
    evidence = {
        "files_scanned": len(targets),
        "total_findings": total_findings,
        "by_kind": dict(sorted(by_kind.items())),
        "flagged_files": flagged_files,
    }

    if total_findings > 0:
        return GateResult(
            gate_id="pstack_astack.slop_scan_dir",
            stack_origin="pstack+astack",
            state=GateState.FAIL,
            summary=(
                f"Slop scan found {total_findings} hygiene issue(s) across "
                f"{len(flagged_files)}/{len(targets)} file(s)."
            ),
            evidence=evidence,
            elapsed_ms=elapsed,
        )

    return GateResult(
        gate_id="pstack_astack.slop_scan_dir",
        stack_origin="pstack+astack",
        state=GateState.PASS,
        summary=f"Slop scan passed across {len(targets)} file(s) with 0 issues.",
        evidence=evidence,
        elapsed_ms=elapsed,
    )


# ---------------------------------------------------------------------------
# 4. astack Root-Cause & TDD Slice Validator
# ---------------------------------------------------------------------------

_ROOT_CAUSE_PATTERN = re.compile(
    r"^\s*Root\s+cause\s*:\s*(?P<defect>.+?)\s+because\s+(?P<mechanism>.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)

_VACUOUS_TERMS: frozenset[str] = frozenset(
    {"tbd", "todo", "unknown", "none", "n/a", "bug", "error", "fixed", "fixed it"}  # slop:ignore
)


def validate_root_cause(explanation: str) -> GateResult:
    """Enforce astack bug-fix format: 'Root cause: <X> because <Y>'."""
    t0 = time.perf_counter()
    if not isinstance(explanation, str) or not explanation.strip():
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="astack.root_cause",
            stack_origin="astack",
            state=GateState.NOT_VERIFIED,
            summary="No root-cause explanation provided.",
            evidence={"expected_format": "Root cause: <X> because <Y>"},
            elapsed_ms=elapsed,
        )

    match = _ROOT_CAUSE_PATTERN.match(explanation.strip())
    elapsed = (time.perf_counter() - t0) * 1000.0
    if not match:
        return GateResult(
            gate_id="astack.root_cause",
            stack_origin="astack",
            state=GateState.FAIL,
            summary="Explanation does not follow 'Root cause: <X> because <Y>'.",
            evidence={
                "expected_format": "Root cause: <X> because <Y>",
                "received": explanation.strip(),
            },
            elapsed_ms=elapsed,
        )

    defect = match.group("defect").strip().rstrip(".")
    mechanism = match.group("mechanism").strip().rstrip(".")
    if (
        len(defect) < 3
        or len(mechanism) < 5
        or defect.lower() in _VACUOUS_TERMS
        or mechanism.lower() in _VACUOUS_TERMS
    ):
        return GateResult(
            gate_id="astack.root_cause",
            stack_origin="astack",
            state=GateState.FAIL,
            summary="Root-cause clauses are too short or vacuous; state concrete defect and causal mechanism.",
            evidence={
                "defect": defect,
                "mechanism": mechanism,
                "expected_format": "Root cause: <X> because <Y>",
            },
            elapsed_ms=elapsed,
        )

    return GateResult(
        gate_id="astack.root_cause",
        stack_origin="astack",
        state=GateState.PASS,
        summary="Root-cause explanation satisfies astack causal format.",
        evidence={"defect": defect, "mechanism": mechanism},
        elapsed_ms=elapsed,
    )


DEFAULT_TDD_IGNORED_FILES: frozenset[str] = frozenset(
    {"__init__.py", "setup.py", "conftest.py"}
)


def validate_tdd_slice(
    root: str | Path,
    *,
    exemptions: Iterable[str] | None = None,
) -> GateResult:
    """Verify every top-level production module has a paired test_<module>.py or explicit exemption."""
    t0 = time.perf_counter()
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="astack.tdd_slice",
            stack_origin="astack",
            state=GateState.NOT_VERIFIED,
            summary=f"Root directory not found: {root}",
            evidence={"production_modules": 0, "paired": [], "exempted": [], "missing": []},
            elapsed_ms=elapsed,
        )

    exempt_set = {Path(e).name for e in (exemptions or ())}
    py_files = sorted(p for p in root_path.iterdir() if p.is_file() and p.suffix == ".py")
    test_names = {p.name for p in py_files if p.name.startswith("test_")}
    tests_subdir = root_path / "tests"
    if tests_subdir.is_dir():
        test_names.update(
            p.name for p in tests_subdir.iterdir() if p.is_file() and p.name.startswith("test_")
        )

    prod_modules = [
        p.name
        for p in py_files
        if not p.name.startswith("test_") and p.name not in DEFAULT_TDD_IGNORED_FILES
    ]

    if not prod_modules:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return GateResult(
            gate_id="astack.tdd_slice",
            stack_origin="astack",
            state=GateState.NOT_VERIFIED,
            summary="No production Python modules found for TDD slice verification.",
            evidence={"production_modules": 0, "paired": [], "exempted": [], "missing": []},
            elapsed_ms=elapsed,
        )

    paired: list[str] = []
    exempted: list[str] = []
    missing: list[str] = []

    for mod in prod_modules:
        expected_test = f"test_{mod}"
        if expected_test in test_names:
            paired.append(mod)
        elif mod in exempt_set:
            exempted.append(mod)
        else:
            missing.append(mod)

    elapsed = (time.perf_counter() - t0) * 1000.0
    covered = len(paired) + len(exempted)
    ratio = round(covered / len(prod_modules), 4)
    evidence = {
        "production_modules": len(prod_modules),
        "paired_count": len(paired),
        "exempted_count": len(exempted),
        "missing_count": len(missing),
        "coverage_ratio": ratio,
        "paired": paired,
        "exempted": exempted,
        "missing": missing,
    }

    if missing:
        return GateResult(
            gate_id="astack.tdd_slice",
            stack_origin="astack",
            state=GateState.FAIL,
            summary=(
                f"TDD slice incomplete: {len(missing)}/{len(prod_modules)} module(s) "
                f"lack paired test_<module>.py."
            ),
            evidence=evidence,
            elapsed_ms=elapsed,
        )

    return GateResult(
        gate_id="astack.tdd_slice",
        stack_origin="astack",
        state=GateState.PASS,
        summary=(
            f"TDD slice complete: {len(paired)} paired, {len(exempted)} exempted "
            f"out of {len(prod_modules)} module(s)."
        ),
        evidence=evidence,
        elapsed_ms=elapsed,
    )


# ---------------------------------------------------------------------------
# 5. mstack safe_delete_plan & gstack /gstack-ship Evidence Receipt
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _reverse_grep_references(
    root_path: Path,
    target_path: Path,
    *,
    exclude_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
) -> list[dict[str, Any]]:
    """Find text/code references to target_path's filename or Python module stem across root_path."""
    terms = {target_path.name}
    if target_path.suffix == ".py" and len(target_path.stem) >= 3:
        terms.add(target_path.stem)
    pattern = re.compile(
        "|".join(r"\b" + re.escape(t) + r"\b" for t in sorted(terms, key=len, reverse=True))
    )

    refs: list[dict[str, Any]] = []
    resolved_target = target_path.resolve()
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(d for d in dirnames if d not in exclude_dirs)
        for fname in sorted(filenames):
            candidate = Path(dirpath) / fname
            if candidate.suffix.lower() in BINARY_EXTENSIONS:
                continue
            if candidate.resolve() == resolved_target:
                continue
            try:
                content = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(content.splitlines(), start=1):
                if pattern.search(line):
                    refs.append(
                        {
                            "file": candidate.relative_to(root_path).as_posix(),
                            "line": lineno,
                            "snippet": line.strip()[:160],
                        }
                    )
    return refs


def safe_delete_plan(
    paths: Sequence[str | Path],
    root: str | Path,
    *,
    trash_dir_name: str = ".shadow/trash/planned_batch",
) -> dict[str, Any]:
    """Generate a reversible trash-move + undo plan with reverse-grep reference audit.

    NEVER deletes or modifies any file on disk.
    """
    t0 = time.perf_counter()
    root_path = Path(root).resolve()
    target_entries: list[dict[str, Any]] = []
    move_commands: list[str] = []
    undo_commands: list[str] = []
    blocked_reasons: list[str] = []
    missing_targets: list[str] = []
    total_refs = 0

    for raw_target in paths:
        cand = Path(raw_target)
        resolved = (root_path / cand).resolve() if not cand.is_absolute() else cand.resolve()

        # FW-T3 & workspace boundary enforcement
        lower_posix = resolved.as_posix().lower()
        if lower_posix.endswith("/vault.db") or lower_posix.endswith(".shadow/vault.db"):  # scanner:ignore
            blocked_reasons.append(f"FW-T3 violation: {raw_target} targets vault.db")  # scanner:ignore
            target_entries.append(
                {
                    "path": str(raw_target),
                    "exists": False,
                    "blocked": True,
                    "reason": "FW-T3 vault.db is strictly immutable.",  # scanner:ignore
                    "reverse_references": [],
                }
            )
            continue

        try:
            rel_posix = resolved.relative_to(root_path).as_posix()
        except ValueError:
            blocked_reasons.append(f"Path escapes root boundary: {raw_target}")
            target_entries.append(
                {
                    "path": str(raw_target),
                    "exists": resolved.exists(),
                    "blocked": True,
                    "reason": "Target escapes repository root boundary.",
                    "reverse_references": [],
                }
            )
            continue

        if not resolved.exists():
            missing_targets.append(rel_posix)
            target_entries.append(
                {
                    "path": rel_posix,
                    "exists": False,
                    "blocked": False,
                    "reverse_references": [],
                }
            )
            continue

        refs = _reverse_grep_references(root_path, resolved)
        total_refs += len(refs)
        trash_dest = f"{trash_dir_name}/{rel_posix}"
        trash_parent = Path(trash_dest).parent.as_posix()
        move_cmd = f"mkdir -p {trash_parent} && mv {rel_posix} {trash_dest}"
        undo_cmd = f"mv {trash_dest} {rel_posix}"
        move_commands.append(move_cmd)
        undo_commands.append(undo_cmd)

        entry: dict[str, Any] = {
            "path": rel_posix,
            "exists": True,
            "blocked": False,
            "size_bytes": resolved.stat().st_size if resolved.is_file() else 0,
            "sha256": _sha256_file(resolved) if resolved.is_file() else None,
            "reverse_reference_count": len(refs),
            "reverse_references": refs,
            "trash_destination": trash_dest,
            "move_command": move_cmd,
            "undo_command": undo_cmd,
        }
        target_entries.append(entry)

    if blocked_reasons:
        plan_state = GateState.BLOCKED
        summary = f"Safe delete plan BLOCKED: {'; '.join(blocked_reasons)}."
    elif not target_entries or missing_targets:
        plan_state = GateState.NOT_VERIFIED
        summary = (
            "No targets supplied."
            if not target_entries
            else f"Missing target(s) cannot be verified: {', '.join(missing_targets)}."
        )
    elif total_refs > 0:
        plan_state = GateState.FAIL
        summary = (
            f"Deletion unsafe without refactoring: {total_refs} reverse reference(s) "
            f"found across repository."
        )
    else:
        plan_state = GateState.PASS
        summary = (
            f"Safe delete plan ready for {len(target_entries)} target(s) "
            f"with 0 reverse references (dry-run only)."
        )

    elapsed = (time.perf_counter() - t0) * 1000.0
    gate = GateResult(
        gate_id="mstack.safe_delete_plan",
        stack_origin="mstack",
        state=plan_state,
        summary=summary,
        evidence={
            "target_count": len(target_entries),
            "total_reverse_references": total_refs,
            "blocked_reasons": blocked_reasons,
            "missing_targets": missing_targets,
            "dry_run": True,
        },
        elapsed_ms=elapsed,
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "dry_run": True,
        "deleted_anything": False,
        "state": plan_state.value,
        "summary": summary,
        "targets": target_entries,
        "total_reverse_references": total_refs,
        "move_commands": move_commands,
        "undo_commands": list(reversed(undo_commands)),
        "gate_result": gate.to_dict(),
    }


@dataclasses.dataclass(frozen=True)
class ShipEvidenceReceipt:
    """Deterministic SHA-256-sealed /gstack-ship evidence receipt."""

    schema_version: str
    root_name: str
    overall_state: GateState
    overall_passed: bool
    gate_counts: dict[str, int]
    gates: tuple[GateResult, ...]
    evidence_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "root_name": self.root_name,
            "overall_state": self.overall_state.value,
            "overall_passed": self.overall_passed,
            "gate_counts": self.gate_counts,
            "gates": [g.to_dict() for g in self.gates],
            "evidence_sha256": self.evidence_sha256,
        }


def compute_evidence_sha256(
    *,
    root_name: str,
    overall_state: GateState,
    passed: bool,
    gate_counts: dict[str, int],
    gates: Sequence[GateResult],
) -> str:
    """Compute deterministic SHA-256 over canonical gate evidence (excluding volatile timings)."""
    canonical_payload = {
        "schema_version": SCHEMA_VERSION,
        "root_name": root_name,
        "overall_state": overall_state.value,
        "overall_passed": passed,
        "gate_counts": gate_counts,
        "gates": [g.canonical_dict() for g in gates],
    }
    encoded = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_ship_evidence(
    root: str | Path,
    *,
    gates: Sequence[GateResult] | None = None,
    guard_commands: Sequence[str] | None = None,
    root_cause_notes: Sequence[str] | None = None,
    tdd_exemptions: Iterable[str] | None = None,
    slop_files: Sequence[str | Path] | None = None,
) -> ShipEvidenceReceipt:
    """Aggregate dev-stack gates into a deterministic SHA-256-sealed ShipEvidenceReceipt."""
    root_path = Path(root).resolve()
    root_name = root_path.name or str(root_path)

    collected: list[GateResult]
    if gates is not None:
        collected = list(gates)
    else:
        collected = [
            slop_scan_dir(root_path, file_paths=slop_files),
            validate_tdd_slice(root_path, exemptions=tdd_exemptions),
        ]
        for idx, cmd in enumerate(guard_commands or ()):
            res = guard_command_check(cmd)
            if len(guard_commands or ()) > 1:
                res = dataclasses.replace(res, gate_id=f"{res.gate_id}.{idx}")
            collected.append(res)
        for idx, note in enumerate(root_cause_notes or ()):
            res = validate_root_cause(note)
            if len(root_cause_notes or ()) > 1:
                res = dataclasses.replace(res, gate_id=f"{res.gate_id}.{idx}")
            collected.append(res)

    counts = count_gate_states(collected)
    agg_state = aggregate_gate_state(collected)
    passed = overall_passed(collected)
    digest = compute_evidence_sha256(
        root_name=root_name,
        overall_state=agg_state,
        passed=passed,
        gate_counts=counts,
        gates=collected,
    )

    return ShipEvidenceReceipt(
        schema_version=SCHEMA_VERSION,
        root_name=root_name,
        overall_state=agg_state,
        overall_passed=passed,
        gate_counts=counts,
        gates=tuple(collected),
        evidence_sha256=digest,
    )


# ---------------------------------------------------------------------------
# 6. Demo & CLI Interface
# ---------------------------------------------------------------------------


def run_demo() -> dict[str, Any]:
    """Run a self-contained deterministic demo exercising all 4 dev-stack engines."""
    with tempfile.TemporaryDirectory(prefix="dev_stack_gates_demo_") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "clean_worker.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
        )
        (tmp_path / "test_clean_worker.py").write_text(
            "import unittest\nfrom clean_worker import add\n\n"
            "class TestClean(unittest.TestCase):\n"
            "    def test_add(self) -> None:\n"
            "        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )
        (tmp_path / "orphan_helper.py").write_text(
            "def helper() -> str:\n    return 'ok'\n",
            encoding="utf-8",
        )
        (tmp_path / "notes.md").write_text(
            "# Notes\nWe should delve into synergistic workflows.\n",  # slop:ignore
            encoding="utf-8",
        )

        # 1. mstack 4-state invariant check (NOT_VERIFIED != PASS)
        sample_not_verified = GateResult(
            gate_id="mstack.sample_unverified",
            stack_origin="mstack",
            state=GateState.NOT_VERIFIED,
            summary="Synthetic unverified gate to prove NOT_VERIFIED != PASS.",
            evidence={"reason": "no_test_run"},
            elapsed_ms=0.0,
        )
        sample_pass = GateResult(
            gate_id="mstack.sample_pass",
            stack_origin="mstack",
            state=GateState.PASS,
            summary="Synthetic passing gate.",
            evidence={"ok": True},
            elapsed_ms=0.0,
        )
        mstack_invariant_ok = (
            overall_passed([sample_pass, sample_not_verified]) is False
            and aggregate_gate_state([sample_pass, sample_not_verified]) is GateState.NOT_VERIFIED
        )

        # 2. gstack /guard checks
        guard_safe = guard_command_check("python3 -m unittest test_dev_stack_gates -v")
        guard_destructive = guard_command_check("rm -rf / && git push --force origin main")
        guard_vault = guard_command_check("sqlite3 .shadow/vault.db 'SELECT * FROM secrets;'")  # scanner:ignore

        # 3. pstack + astack slop scan
        slop_clean = slop_scan_file(tmp_path / "clean_worker.py")
        slop_dirty = slop_scan_file(tmp_path / "notes.md")

        # 4. astack root-cause & TDD slice
        rc_valid = validate_root_cause(
            "Root cause: cache stale read occurred because TTL expiry compared seconds against milliseconds."
        )
        rc_invalid = validate_root_cause("Fixed the caching bug.")
        tdd_check = validate_tdd_slice(tmp_path, exemptions=["orphan_helper.py"])

        # 5. mstack safe_delete_plan (non-destructive dry-run)
        delete_plan = safe_delete_plan(["orphan_helper.py"], tmp_path)

        # 6. gstack /gstack-ship deterministic evidence receipt
        receipt_1 = build_ship_evidence(
            tmp_path,
            gates=[guard_safe, slop_clean, rc_valid, tdd_check],
        )
        receipt_2 = build_ship_evidence(
            tmp_path,
            gates=[guard_safe, slop_clean, rc_valid, tdd_check],
        )

        return {
            "schema_version": SCHEMA_VERSION,
            "mode": "demo",
            "mstack_not_verified_never_passes": mstack_invariant_ok,
            "guard_checks": {
                "safe": guard_safe.to_dict(),
                "destructive": guard_destructive.to_dict(),
                "vault_fw_t3": guard_vault.to_dict(),
            },
            "slop_checks": {
                "clean_file": slop_clean.to_dict(),
                "dirty_file": slop_dirty.to_dict(),
            },
            "astack_checks": {
                "root_cause_valid": rc_valid.to_dict(),
                "root_cause_invalid": rc_invalid.to_dict(),
                "tdd_slice": tdd_check.to_dict(),
            },
            "safe_delete_plan": delete_plan,
            "ship_evidence": receipt_1.to_dict(),
            "ship_evidence_deterministic": receipt_1.evidence_sha256 == receipt_2.evidence_sha256,
        }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dev_stack_gates",
        description="Unified Dev-Stack Gates Engine (pstack + gstack + mstack + astack).",
    )
    parser.add_argument("--demo", action="store_true", help="Run self-contained 4-stack demo.")
    parser.add_argument("--guard-cmd", type=str, help="Scan a command or patch with gstack /guard.")
    parser.add_argument("--slop-scan", type=str, help="Scan a file or directory for slop/hygiene.")
    parser.add_argument("--root-cause", type=str, help="Validate astack root-cause format.")
    parser.add_argument("--ship-check", action="store_true", help="Build /gstack-ship evidence receipt.")
    parser.add_argument("--safe-delete", nargs="+", help="Generate reversible mstack safe_delete_plan.")
    parser.add_argument("--root", type=str, default=".", help="Repository root directory (default: .).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    payload: dict[str, Any]
    exit_code = 0

    if args.demo:
        payload = run_demo()
    elif args.guard_cmd is not None:
        res = guard_command_check(args.guard_cmd)
        payload = res.to_dict()
        exit_code = 0 if res.state is GateState.PASS else 1
    elif args.slop_scan is not None:
        target = Path(args.slop_scan)
        res = slop_scan_file(target) if target.is_file() else slop_scan_dir(target)
        payload = res.to_dict()
        exit_code = 0 if res.state is GateState.PASS else 1
    elif args.root_cause is not None:
        res = validate_root_cause(args.root_cause)
        payload = res.to_dict()
        exit_code = 0 if res.state is GateState.PASS else 1
    elif args.safe_delete:
        payload = safe_delete_plan(args.safe_delete, args.root)
        exit_code = 0 if payload["state"] == GateState.PASS.value else 1
    elif args.ship_check:
        receipt = build_ship_evidence(args.root)
        payload = receipt.to_dict()
        exit_code = 0 if receipt.overall_passed else 1
    else:
        parser.print_help()
        return 2

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
