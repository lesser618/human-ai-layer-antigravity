#!/usr/bin/env python3
"""Dev-Stack Automated Unslop & AST Refactor Engine (Wave 18A).

Pure-Python AST-based code-quality, complexity, and reader-load auditor
operationalizing:
  - pstack: minimize-reader-load, unslop, redesign-from-first-principles
  - astack: diff-clean engineering rules & static hygiene gates
  - mstack: strict 4-state verdict contract (PASS | FAIL | NOT_VERIFIED | BLOCKED)

Strict invariants:
  - 100% Python 3.11+ standard library only, zero external packages, zero cloud tokens.
  - Never touches .shadow/vault.db (FW-T3). # scanner:ignore
  - Deterministic SHA-256 audit sealing (excludes volatile wall-clock timing).
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import re
import sys
import tokenize
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = "dev_stack_unslop.v1.0"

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

_FW_T3_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|/)\.shadow/vault(?:\.db(?:-(?:wal|shm))?|/|$)", re.IGNORECASE),  # scanner:ignore
    re.compile(r"(?:^|/)vault\.db(?:-(?:wal|shm))?$", re.IGNORECASE),  # scanner:ignore
    re.compile(r"(?:^|/)fw[-_]?t3[-_]?vault(?:/|\.|$)", re.IGNORECASE),  # scanner:ignore
)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_TERMINAL_STMTS = (ast.Return, ast.Raise, ast.Break, ast.Continue)

_NESTING_NODES: tuple[type[ast.AST], ...] = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.Match,
)
if hasattr(ast, "TryStar"):
    _NESTING_NODES = (*_NESTING_NODES, ast.TryStar)


class Verdict(str, Enum):
    """Strict 4-state mstack verdict contract.

    Invariant: NOT_VERIFIED never counts as PASS.
    """

    PASS = "PASS"
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT_VERIFIED"
    BLOCKED = "BLOCKED"


class Severity(str, Enum):
    """Severity tiers for AST unslop findings."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclasses.dataclass(frozen=True)
class UnslopThresholds:
    """Configurable thresholds for reader-load and complexity auditing."""

    max_complexity: int = 15
    max_nesting: int = 5
    min_reader_load_score: float = 70.0

    def __post_init__(self) -> None:
        if self.max_complexity < 1:
            raise ValueError("max_complexity must be >= 1")
        if self.max_nesting < 1:
            raise ValueError("max_nesting must be >= 1")
        if not (0.0 <= self.min_reader_load_score <= 100.0):
            raise ValueError("min_reader_load_score must be between 0 and 100")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_complexity": self.max_complexity,
            "max_nesting": self.max_nesting,
            "min_reader_load_score": self.min_reader_load_score,
        }


@dataclasses.dataclass(frozen=True)
class UnslopFinding:
    """Single AST code-quality or reader-load finding."""

    rule_id: str
    pstack_principle: str
    severity: str
    file_path: str
    line: int
    column: int
    symbol: str
    message: str
    suggestion: str
    metric_value: int | None = None
    threshold: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "pstack_principle": self.pstack_principle,
            "severity": self.severity,
            "file_path": self.file_path,
            "line": self.line,
            "column": self.column,
            "symbol": self.symbol,
            "message": self.message,
            "suggestion": self.suggestion,
            "metric_value": self.metric_value,
            "threshold": self.threshold,
        }


@dataclasses.dataclass(frozen=True)
class FunctionMetric:
    """Per-function McCabe complexity and nesting depth telemetry."""

    name: str
    qualname: str
    line: int
    end_line: int
    cyclomatic_complexity: int
    max_nesting_depth: int
    statement_count: int
    is_async: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qualname": self.qualname,
            "line": self.line,
            "end_line": self.end_line,
            "cyclomatic_complexity": self.cyclomatic_complexity,
            "max_nesting_depth": self.max_nesting_depth,
            "statement_count": self.statement_count,
            "is_async": self.is_async,
        }


@dataclasses.dataclass(frozen=True)
class FileAuditReport:
    """Deterministic AST audit result for a single Python source or file."""

    schema_version: str
    target: str
    verdict: str
    passed: bool
    reader_load_score: float
    thresholds: dict[str, Any]
    line_count: int
    token_count: int
    function_count: int
    max_complexity_observed: int
    max_nesting_observed: int
    findings: tuple[UnslopFinding, ...]
    functions: tuple[FunctionMetric, ...]
    severity_counts: dict[str, int]
    rule_counts: dict[str, int]
    reason: str
    audit_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "target": self.target,
            "verdict": self.verdict,
            "passed": self.passed,
            "reader_load_score": self.reader_load_score,
            "thresholds": self.thresholds,
            "line_count": self.line_count,
            "token_count": self.token_count,
            "function_count": self.function_count,
            "max_complexity_observed": self.max_complexity_observed,
            "max_nesting_observed": self.max_nesting_observed,
            "severity_counts": self.severity_counts,
            "rule_counts": self.rule_counts,
            "findings": [f.to_dict() for f in self.findings],
            "functions": [fn.to_dict() for fn in self.functions],
            "reason": self.reason,
            "audit_sha256": self.audit_sha256,
        }


@dataclasses.dataclass(frozen=True)
class DirectoryAuditReport:
    """Deterministic AST audit result across a directory tree."""

    schema_version: str
    target: str
    verdict: str
    passed: bool
    reader_load_score: float
    thresholds: dict[str, Any]
    files_scanned: int
    verdict_counts: dict[str, int]
    severity_counts: dict[str, int]
    rule_counts: dict[str, int]
    max_complexity_observed: int
    max_nesting_observed: int
    file_reports: tuple[FileAuditReport, ...]
    reason: str
    audit_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "target": self.target,
            "verdict": self.verdict,
            "passed": self.passed,
            "reader_load_score": self.reader_load_score,
            "thresholds": self.thresholds,
            "files_scanned": self.files_scanned,
            "verdict_counts": self.verdict_counts,
            "severity_counts": self.severity_counts,
            "rule_counts": self.rule_counts,
            "max_complexity_observed": self.max_complexity_observed,
            "max_nesting_observed": self.max_nesting_observed,
            "file_reports": [r.to_dict() for r in self.file_reports],
            "reason": self.reason,
            "audit_sha256": self.audit_sha256,
        }


# ---------------------------------------------------------------------------
# FW-T3 Firewall, Deterministic Hashing & Scoring Helpers
# ---------------------------------------------------------------------------


def is_fw_t3_blocked_path(target: str | Path) -> bool:
    """Return True if target references .shadow/vault.db or FW-T3 storage."""  # scanner:ignore
    raw = str(target).replace("\\", "/")
    candidates = [raw]
    with contextlib.suppress(OSError):
        candidates.append(str(Path(target).resolve()).replace("\\", "/"))
    for candidate in candidates:
        for pattern in _FW_T3_PATH_PATTERNS:
            if pattern.search(candidate):
                return True
    return False


def compute_audit_sha256(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical JSON."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _resolve_thresholds(
    thresholds: UnslopThresholds | None,
    max_complexity: int | None,
    max_nesting: int | None,
    min_reader_load_score: float | None = None,
) -> UnslopThresholds:
    base = thresholds or UnslopThresholds()
    return UnslopThresholds(
        max_complexity=base.max_complexity if max_complexity is None else max_complexity,
        max_nesting=base.max_nesting if max_nesting is None else max_nesting,
        min_reader_load_score=(
            base.min_reader_load_score
            if min_reader_load_score is None
            else min_reader_load_score
        ),
    )


def compute_reader_load_score(findings: Sequence[UnslopFinding]) -> float:
    """Compute a 0-100 reader-load cleanliness score (100 = cleanest)."""
    penalty = 0.0
    for finding in findings:
        if finding.severity == Severity.HIGH.value:
            penalty += 12.0
            if (
                finding.metric_value is not None
                and finding.threshold is not None
                and finding.metric_value > finding.threshold
            ):
                penalty += min(10.0, float(finding.metric_value - finding.threshold))
        elif finding.severity == Severity.MEDIUM.value:
            penalty += 5.0
        else:
            penalty += 2.0
    return round(max(0.0, min(100.0, 100.0 - penalty)), 2)


def _summarize_findings(
    findings: Sequence[UnslopFinding],
) -> tuple[dict[str, int], dict[str, int]]:
    severity_counts = {sev.value: 0 for sev in Severity}
    rule_counts: dict[str, int] = {}
    for finding in findings:
        severity_counts[finding.severity] = severity_counts.get(finding.severity, 0) + 1
        rule_counts[finding.rule_id] = rule_counts.get(finding.rule_id, 0) + 1
    return severity_counts, dict(sorted(rule_counts.items()))


def _count_tokens(source: str) -> int:
    ignored = {
        tokenize.ENCODING,
        tokenize.ENDMARKER,
        tokenize.NEWLINE,
        tokenize.NL,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.COMMENT,
    }
    count = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type not in ignored:
                count += 1
    except (tokenize.TokenError, IndentationError):
        return count
    return count


# ---------------------------------------------------------------------------
# AST Metric Calculators: Complexity & Nesting
# ---------------------------------------------------------------------------


def _decision_increment(node: ast.AST) -> int:
    if isinstance(node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While)):
        return 1
    if isinstance(node, (ast.ExceptHandler, ast.With, ast.AsyncWith, ast.Assert)):
        return 1
    if isinstance(node, ast.BoolOp):
        return max(0, len(node.values) - 1)
    if isinstance(node, ast.comprehension):
        return 1 + len(node.ifs)
    if isinstance(node, ast.match_case):
        is_wildcard = isinstance(node.pattern, ast.MatchAs) and node.pattern.pattern is None
        return 0 if is_wildcard else 1
    return 0


def compute_cyclomatic_complexity(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Compute McCabe cyclomatic complexity for a single function body."""
    complexity = 1
    stack: list[ast.AST] = list(func_node.body)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        complexity += _decision_increment(current)
        stack.extend(ast.iter_child_nodes(current))
    return complexity


def _walk_nesting_stmts(stmts: Sequence[ast.stmt], depth: int) -> int:
    peak = depth
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If):
            next_depth = depth + 1
            peak = max(peak, next_depth, _walk_nesting_stmts(stmt.body, next_depth))
            if len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
                peak = max(peak, _walk_nesting_stmts(stmt.orelse, depth))
            elif stmt.orelse:
                peak = max(peak, _walk_nesting_stmts(stmt.orelse, next_depth))
        elif isinstance(stmt, _NESTING_NODES):
            next_depth = depth + 1
            peak = max(peak, next_depth)
            for child_block in _iter_child_blocks(stmt):
                peak = max(peak, _walk_nesting_stmts(child_block, next_depth))
    return peak


def _iter_child_blocks(stmt: ast.stmt) -> list[Sequence[ast.stmt]]:
    blocks: list[Sequence[ast.stmt]] = []
    for attr in ("body", "orelse", "finalbody"):
        child = getattr(stmt, attr, None)
        if isinstance(child, list) and child:
            blocks.append(child)
    handlers = getattr(stmt, "handlers", None)
    if isinstance(handlers, list):
        blocks.extend(h.body for h in handlers)
    cases = getattr(stmt, "cases", None)
    if isinstance(cases, list):
        blocks.extend(c.body for c in cases)
    return blocks


def compute_max_nesting_depth(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Compute maximum compound control-flow nesting depth inside a function."""
    return _walk_nesting_stmts(func_node.body, 0)


def _count_function_statements(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    count = 0
    stack: list[ast.AST] = list(func_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.stmt):
            count += 1
        stack.extend(ast.iter_child_nodes(node))
    return count


# ---------------------------------------------------------------------------
# AST Detectors: Imports, Unreachable Code, Trivial Wrappers, Bare/Empty Except
# ---------------------------------------------------------------------------


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _extract_dunder_all_names(tree: ast.Module) -> set[str]:
    exported: set[str] = set()
    for stmt in tree.body:
        target_is_all = False
        value: ast.expr | None = None
        if isinstance(stmt, ast.Assign):
            target_is_all = any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets
            )
            value = stmt.value
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)) and isinstance(stmt.target, ast.Name):
            target_is_all = stmt.target.id == "__all__"
            value = stmt.value
        if target_is_all and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    exported.add(elt.value)
    return exported


def _collect_annotation_string_refs(node: ast.AST, refs: set[str]) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            refs.update(_IDENT_RE.findall(sub.value))


def _collect_function_annotation_refs(
    node: ast.FunctionDef | ast.AsyncFunctionDef, refs: set[str]
) -> None:
    if node.returns is not None:
        _collect_annotation_string_refs(node.returns, refs)
    all_args = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ]
    if node.args.vararg is not None:
        all_args.append(node.args.vararg)
    if node.args.kwarg is not None:
        all_args.append(node.args.kwarg)
    for arg in all_args:
        if arg.annotation is not None:
            _collect_annotation_string_refs(arg.annotation, refs)


def _collect_referenced_names(tree: ast.Module) -> set[str]:
    refs = _extract_dunder_all_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Load, ast.Del)):
            refs.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_function_annotation_refs(node, refs)
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            _collect_annotation_string_refs(node.annotation, refs)
    return refs


def _record_import_aliases(
    stmt: ast.Import | ast.ImportFrom,
    collected: list[tuple[str, str, int, int]],
) -> None:
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            bound = alias.asname or alias.name.split(".")[0]
            collected.append((bound, alias.name, stmt.lineno, stmt.col_offset))
        return
    if stmt.module == "__future__":
        return
    for alias in stmt.names:
        if alias.name == "*":
            continue
        bound = alias.asname or alias.name
        source_name = f"{stmt.module or ''}.{alias.name}".lstrip(".")
        collected.append((bound, source_name, stmt.lineno, stmt.col_offset))


def _collect_imports(
    stmts: Sequence[ast.stmt],
    in_type_checking: bool,
    collected: list[tuple[str, str, int, int]],
) -> None:
    for stmt in stmts:
        if isinstance(stmt, ast.If):
            guard = in_type_checking or _is_type_checking_guard(stmt.test)
            _collect_imports(stmt.body, guard, collected)
            _collect_imports(stmt.orelse, in_type_checking, collected)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            if not in_type_checking:
                _record_import_aliases(stmt, collected)
        else:
            for child_block in _iter_child_blocks(stmt):
                _collect_imports(child_block, in_type_checking, collected)


def detect_unused_imports(tree: ast.Module, file_path: str) -> list[UnslopFinding]:
    """Detect imported bindings never referenced in code, annotations, or __all__."""
    imported: list[tuple[str, str, int, int]] = []
    _collect_imports(tree.body, False, imported)
    referenced = _collect_referenced_names(tree)
    findings: list[UnslopFinding] = []
    seen_unused: set[tuple[str, int]] = set()
    for bound, source_name, line, col in imported:
        if bound in {"_", "TYPE_CHECKING"} or bound in referenced:
            continue
        key = (bound, line)
        if key in seen_unused:
            continue
        seen_unused.add(key)
        findings.append(
            UnslopFinding(
                rule_id="unused_import",
                pstack_principle="unslop",
                severity=Severity.MEDIUM.value,
                file_path=file_path,
                line=line,
                column=col,
                symbol=bound,
                message=f"Unused import '{bound}' (from '{source_name}').",
                suggestion=f"Remove unused import '{bound}' to eliminate dead module noise.",
            )
        )
    return findings


def _check_unreachable_block(
    stmts: Sequence[ast.stmt],
    file_path: str,
    symbol: str,
    findings: list[UnslopFinding],
) -> None:
    for idx, stmt in enumerate(stmts):
        if isinstance(stmt, _TERMINAL_STMTS) and idx + 1 < len(stmts):
            dead_stmt = stmts[idx + 1]
            term_name = type(stmt).__name__.lower()
            findings.append(
                UnslopFinding(
                    rule_id="unreachable_code",
                    pstack_principle="unslop",
                    severity=Severity.HIGH.value,
                    file_path=file_path,
                    line=dead_stmt.lineno,
                    column=dead_stmt.col_offset,
                    symbol=symbol,
                    message=(
                        f"Unreachable statement after '{term_name}' "
                        f"at line {stmt.lineno}."
                    ),
                    suggestion="Delete dead statements following unconditional control transfer.",
                )
            )
            break
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            child_sym = f"{symbol}.{stmt.name}" if symbol != "<module>" else stmt.name
            _check_unreachable_block(stmt.body, file_path, child_sym, findings)
        else:
            for child_block in _iter_child_blocks(stmt):
                _check_unreachable_block(child_block, file_path, symbol, findings)


def detect_unreachable_code(tree: ast.Module, file_path: str) -> list[UnslopFinding]:
    """Detect statements appearing after return/raise/break/continue in the same block."""
    findings: list[UnslopFinding] = []
    _check_unreachable_block(tree.body, file_path, "<module>", findings)
    return findings


def _strip_leading_docstring(body: Sequence[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return list(body[1:])
    return list(body)


def _extract_forwarded_call_params(call: ast.Call) -> tuple[bool, list[str], set[str], str | None]:
    pos_names: list[str] = []
    kw_names: set[str] = set()
    kwstar_name: str | None = None
    for arg in call.args:
        if isinstance(arg, ast.Name):
            pos_names.append(arg.id)
        elif isinstance(arg, ast.Starred) and isinstance(arg.value, ast.Name):
            pos_names.append(f"*{arg.value.id}")
        else:
            return False, [], set(), None
    for kw in call.keywords:
        if kw.arg is None:
            if isinstance(kw.value, ast.Name):
                kwstar_name = kw.value.id
            else:
                return False, [], set(), None
        elif isinstance(kw.value, ast.Name) and kw.value.id == kw.arg:
            kw_names.add(kw.arg)
        else:
            return False, [], set(), None
    return True, pos_names, kw_names, kwstar_name


def _unwrap_single_return_call(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> ast.Call | None:
    effective_body = _strip_leading_docstring(func_node.body)
    if len(effective_body) != 1 or not isinstance(effective_body[0], ast.Return):
        return None
    ret_val = effective_body[0].value
    if isinstance(func_node, ast.AsyncFunctionDef) and isinstance(ret_val, ast.Await):
        ret_val = ret_val.value
    return ret_val if isinstance(ret_val, ast.Call) else None


def _expected_signature_params(
    args: ast.arguments, in_class: bool
) -> tuple[list[str], set[str], str | None]:
    pos_params = [a.arg for a in (*args.posonlyargs, *args.args)]
    if in_class and pos_params and pos_params[0] in {"self", "cls"}:
        pos_params = pos_params[1:]
    if args.vararg is not None:
        pos_params.append(f"*{args.vararg.arg}")
    kw_params = {a.arg for a in args.kwonlyargs}
    kwstar = args.kwarg.arg if args.kwarg is not None else None
    return pos_params, kw_params, kwstar


def _is_trivial_passthrough_wrapper(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    in_class: bool,
) -> bool:
    if func_node.decorator_list:
        return False
    if func_node.name.startswith("__") and func_node.name.endswith("__"):
        return False
    args = func_node.args
    if args.defaults or any(d is not None for d in args.kw_defaults):
        return False
    call = _unwrap_single_return_call(func_node)
    if call is None:
        return False
    pure_forward, call_pos, call_kw, call_kwstar = _extract_forwarded_call_params(call)
    if not pure_forward:
        return False
    expected_pos, expected_kw, expected_kwstar = _expected_signature_params(args, in_class)
    return (
        call_pos == expected_pos
        and call_kw == expected_kw
        and call_kwstar == expected_kwstar
    )


def _is_empty_handler_body(body: Sequence[ast.stmt]) -> bool:
    effective = _strip_leading_docstring(body)
    if not effective:
        return True
    for stmt in effective:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            continue
        return False
    return True


def detect_except_antipatterns(tree: ast.Module, file_path: str) -> list[UnslopFinding]:
    """Detect bare 'except:' and empty 'except: pass' exception swallowing."""
    findings: list[UnslopFinding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        is_bare = node.type is None
        is_empty = _is_empty_handler_body(node.body)
        if is_bare:
            findings.append(
                UnslopFinding(
                    rule_id="bare_except",
                    pstack_principle="astack-diff-clean",
                    severity=Severity.HIGH.value,
                    file_path=file_path,
                    line=node.lineno,
                    column=node.col_offset,
                    symbol="except",
                    message="Bare 'except:' catches BaseException (including KeyboardInterrupt/SystemExit).",
                    suggestion="Catch specific exception types (e.g., 'except ValueError:') and handle or re-raise.",
                )
            )
        if is_empty:
            findings.append(
                UnslopFinding(
                    rule_id="empty_except",
                    pstack_principle="unslop",
                    severity=Severity.HIGH.value,
                    file_path=file_path,
                    line=node.lineno,
                    column=node.col_offset,
                    symbol="except",
                    message="Empty 'except: pass' silently swallows exceptions and hides root causes.",
                    suggestion="Log, handle explicitly, or narrow with contextlib.suppress(...) when intentional.",
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Function & Module AST Audit Pipeline
# ---------------------------------------------------------------------------


def _audit_functions(
    stmts: Sequence[ast.stmt],
    file_path: str,
    prefix: str,
    in_class: bool,
    thresholds: UnslopThresholds,
    metrics: list[FunctionMetric],
    findings: list[UnslopFinding],
) -> None:
    for stmt in stmts:
        if isinstance(stmt, ast.ClassDef):
            class_prefix = f"{prefix}.{stmt.name}" if prefix else stmt.name
            _audit_functions(
                stmt.body, file_path, class_prefix, True, thresholds, metrics, findings
            )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{prefix}.{stmt.name}" if prefix else stmt.name
            complexity = compute_cyclomatic_complexity(stmt)
            nesting = compute_max_nesting_depth(stmt)
            stmt_count = _count_function_statements(stmt)
            metrics.append(
                FunctionMetric(
                    name=stmt.name,
                    qualname=qualname,
                    line=stmt.lineno,
                    end_line=stmt.end_lineno or stmt.lineno,
                    cyclomatic_complexity=complexity,
                    max_nesting_depth=nesting,
                    statement_count=stmt_count,
                    is_async=isinstance(stmt, ast.AsyncFunctionDef),
                )
            )
            if complexity > thresholds.max_complexity:
                findings.append(
                    UnslopFinding(
                        rule_id="high_complexity",
                        pstack_principle="redesign-from-first-principles",
                        severity=Severity.HIGH.value,
                        file_path=file_path,
                        line=stmt.lineno,
                        column=stmt.col_offset,
                        symbol=qualname,
                        message=(
                            f"Function '{qualname}' has McCabe complexity {complexity} "
                            f"(threshold <= {thresholds.max_complexity})."
                        ),
                        suggestion="Decompose branching logic into cohesive, single-responsibility helpers.",
                        metric_value=complexity,
                        threshold=thresholds.max_complexity,
                    )
                )
            if nesting > thresholds.max_nesting:
                findings.append(
                    UnslopFinding(
                        rule_id="deep_nesting",
                        pstack_principle="minimize-reader-load",
                        severity=Severity.HIGH.value,
                        file_path=file_path,
                        line=stmt.lineno,
                        column=stmt.col_offset,
                        symbol=qualname,
                        message=(
                            f"Function '{qualname}' reaches nesting depth {nesting} "
                            f"(threshold <= {thresholds.max_nesting})."
                        ),
                        suggestion="Use early returns/guard clauses or extract inner loops to flatten control flow.",
                        metric_value=nesting,
                        threshold=thresholds.max_nesting,
                    )
                )
            if _is_trivial_passthrough_wrapper(stmt, in_class=in_class):
                findings.append(
                    UnslopFinding(
                        rule_id="trivial_wrapper",
                        pstack_principle="minimize-reader-load",
                        severity=Severity.MEDIUM.value,
                        file_path=file_path,
                        line=stmt.lineno,
                        column=stmt.col_offset,
                        symbol=qualname,
                        message=(
                            f"Trivial one-line pass-through wrapper '{qualname}' "
                            "adds indirection without abstraction value."
                        ),
                        suggestion="Call the underlying function directly or add meaningful domain invariants.",
                    )
                )
            _audit_functions(
                stmt.body, file_path, qualname, False, thresholds, metrics, findings
            )


def _build_non_analyzed_report(
    target: str,
    verdict: Verdict,
    reason: str,
    thresholds: UnslopThresholds,
    line_count: int = 0,
    token_count: int = 0,
) -> FileAuditReport:
    severity_counts = {sev.value: 0 for sev in Severity}
    rule_counts: dict[str, int] = {}
    score = 0.0
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target": target,
        "verdict": verdict.value,
        "passed": False,
        "reader_load_score": score,
        "thresholds": thresholds.to_dict(),
        "line_count": line_count,
        "token_count": token_count,
        "function_count": 0,
        "max_complexity_observed": 0,
        "max_nesting_observed": 0,
        "severity_counts": severity_counts,
        "rule_counts": rule_counts,
        "findings": [],
        "functions": [],
        "reason": reason,
    }
    return FileAuditReport(
        schema_version=SCHEMA_VERSION,
        target=target,
        verdict=verdict.value,
        passed=False,
        reader_load_score=score,
        thresholds=thresholds.to_dict(),
        line_count=line_count,
        token_count=token_count,
        function_count=0,
        max_complexity_observed=0,
        max_nesting_observed=0,
        findings=(),
        functions=(),
        severity_counts=severity_counts,
        rule_counts=rule_counts,
        reason=reason,
        audit_sha256=compute_audit_sha256(payload),
    )


def analyze_python_source(
    source: str,
    *,
    filename: str = "<string>",
    thresholds: UnslopThresholds | None = None,
    max_complexity: int | None = None,
    max_nesting: int | None = None,
    min_reader_load_score: float | None = None,
) -> FileAuditReport:
    """Analyze Python source code via AST and return a deterministic FileAuditReport."""
    cfg = _resolve_thresholds(thresholds, max_complexity, max_nesting, min_reader_load_score)
    if is_fw_t3_blocked_path(filename):
        return _build_non_analyzed_report(
            target=filename,
            verdict=Verdict.BLOCKED,
            reason=f"FW-T3 Hard Context Firewall blocked path '{filename}'.",
            thresholds=cfg,
        )

    line_count = len(source.splitlines())
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return _build_non_analyzed_report(
            target=filename,
            verdict=Verdict.NOT_VERIFIED,
            reason=f"SyntaxError at line {exc.lineno}: {exc.msg}",
            thresholds=cfg,
            line_count=line_count,
            token_count=0,
        )

    token_count = _count_tokens(source)
    metrics: list[FunctionMetric] = []
    findings: list[UnslopFinding] = []
    _audit_functions(tree.body, filename, "", False, cfg, metrics, findings)
    findings.extend(detect_unused_imports(tree, filename))
    findings.extend(detect_unreachable_code(tree, filename))
    findings.extend(detect_except_antipatterns(tree, filename))
    findings.sort(key=lambda f: (f.line, f.column, f.rule_id, f.symbol))

    severity_counts, rule_counts = _summarize_findings(findings)
    score = compute_reader_load_score(findings)
    max_comp = max((m.cyclomatic_complexity for m in metrics), default=0)
    max_nest = max((m.max_nesting_depth for m in metrics), default=0)

    has_high = severity_counts.get(Severity.HIGH.value, 0) > 0
    if has_high or score < cfg.min_reader_load_score:
        verdict = Verdict.FAIL
        reason = (
            f"Audit failed: {severity_counts[Severity.HIGH.value]} high-severity finding(s), "
            f"reader_load_score={score} (min {cfg.min_reader_load_score})."
        )
    else:
        verdict = Verdict.PASS
        reason = (
            f"Audit passed: 0 high-severity findings, "
            f"{len(findings)} total finding(s), reader_load_score={score}."
        )

    passed = verdict is Verdict.PASS
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target": filename,
        "verdict": verdict.value,
        "passed": passed,
        "reader_load_score": score,
        "thresholds": cfg.to_dict(),
        "line_count": line_count,
        "token_count": token_count,
        "function_count": len(metrics),
        "max_complexity_observed": max_comp,
        "max_nesting_observed": max_nest,
        "severity_counts": severity_counts,
        "rule_counts": rule_counts,
        "findings": [f.to_dict() for f in findings],
        "functions": [m.to_dict() for m in metrics],
        "reason": reason,
    }
    return FileAuditReport(
        schema_version=SCHEMA_VERSION,
        target=filename,
        verdict=verdict.value,
        passed=passed,
        reader_load_score=score,
        thresholds=cfg.to_dict(),
        line_count=line_count,
        token_count=token_count,
        function_count=len(metrics),
        max_complexity_observed=max_comp,
        max_nesting_observed=max_nest,
        findings=tuple(findings),
        functions=tuple(metrics),
        severity_counts=severity_counts,
        rule_counts=rule_counts,
        reason=reason,
        audit_sha256=compute_audit_sha256(payload),
    )


def analyze_file(
    path: str | Path,
    *,
    thresholds: UnslopThresholds | None = None,
    max_complexity: int | None = None,
    max_nesting: int | None = None,
    min_reader_load_score: float | None = None,
) -> FileAuditReport:
    """Analyze a Python file on disk, enforcing FW-T3 blocking and 4-state verdicts."""
    cfg = _resolve_thresholds(thresholds, max_complexity, max_nesting, min_reader_load_score)
    target_str = str(path)
    if is_fw_t3_blocked_path(target_str):
        return _build_non_analyzed_report(
            target=target_str,
            verdict=Verdict.BLOCKED,
            reason=f"FW-T3 Hard Context Firewall blocked file '{target_str}'.",
            thresholds=cfg,
        )

    file_path = Path(path)
    if not file_path.exists():
        return _build_non_analyzed_report(
            target=target_str,
            verdict=Verdict.NOT_VERIFIED,
            reason=f"Target file does not exist: '{target_str}'.",
            thresholds=cfg,
        )
    if not file_path.is_file():
        return _build_non_analyzed_report(
            target=target_str,
            verdict=Verdict.NOT_VERIFIED,
            reason=f"Target path is not a regular file: '{target_str}'.",
            thresholds=cfg,
        )
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _build_non_analyzed_report(
            target=target_str,
            verdict=Verdict.NOT_VERIFIED,
            reason=f"Could not read UTF-8 source from '{target_str}': {exc}",
            thresholds=cfg,
        )

    return analyze_python_source(source, filename=target_str, thresholds=cfg)


def _discover_python_files(root: Path, skip_dirs: frozenset[str]) -> list[Path]:
    discovered: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            candidate = Path(dirpath) / name
            if not is_fw_t3_blocked_path(candidate):
                discovered.append(candidate)
    return discovered


def _aggregate_directory_verdict(file_reports: Sequence[FileAuditReport]) -> tuple[Verdict, str]:
    if not file_reports:
        return Verdict.NOT_VERIFIED, "No Python files found to verify in directory."
    verdicts = {r.verdict for r in file_reports}
    if Verdict.BLOCKED.value in verdicts:
        return Verdict.BLOCKED, "One or more targets triggered FW-T3 BLOCKED state."
    if Verdict.FAIL.value in verdicts:
        failed = sum(1 for r in file_reports if r.verdict == Verdict.FAIL.value)
        return Verdict.FAIL, f"{failed} of {len(file_reports)} file(s) failed unslop audit."
    if Verdict.NOT_VERIFIED.value in verdicts:
        unverified = sum(1 for r in file_reports if r.verdict == Verdict.NOT_VERIFIED.value)
        return (
            Verdict.NOT_VERIFIED,
            f"{unverified} of {len(file_reports)} file(s) could not be verified.",
        )
    return Verdict.PASS, f"All {len(file_reports)} Python file(s) passed unslop audit."


def _build_empty_directory_report(
    target_str: str,
    verdict: Verdict,
    reason: str,
    cfg: UnslopThresholds,
) -> DirectoryAuditReport:
    verdict_counts = {v.value: 0 for v in Verdict}
    severity_counts = {s.value: 0 for s in Severity}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target": target_str,
        "verdict": verdict.value,
        "passed": False,
        "reader_load_score": 0.0,
        "thresholds": cfg.to_dict(),
        "files_scanned": 0,
        "verdict_counts": verdict_counts,
        "severity_counts": severity_counts,
        "rule_counts": {},
        "max_complexity_observed": 0,
        "max_nesting_observed": 0,
        "file_reports": [],
        "reason": reason,
    }
    return DirectoryAuditReport(
        schema_version=SCHEMA_VERSION,
        target=target_str,
        verdict=verdict.value,
        passed=False,
        reader_load_score=0.0,
        thresholds=cfg.to_dict(),
        files_scanned=0,
        verdict_counts=verdict_counts,
        severity_counts=severity_counts,
        rule_counts={},
        max_complexity_observed=0,
        max_nesting_observed=0,
        file_reports=(),
        reason=reason,
        audit_sha256=compute_audit_sha256(payload),
    )


def _merge_directory_stats(
    reports: Sequence[FileAuditReport],
) -> tuple[dict[str, int], dict[str, int], dict[str, int], float, int, int]:
    verdict_counts = {v.value: 0 for v in Verdict}
    severity_counts = {s.value: 0 for s in Severity}
    rule_counts: dict[str, int] = {}
    for report in reports:
        verdict_counts[report.verdict] = verdict_counts.get(report.verdict, 0) + 1
        for sev, count in report.severity_counts.items():
            severity_counts[sev] = severity_counts.get(sev, 0) + count
        for rule, count in report.rule_counts.items():
            rule_counts[rule] = rule_counts.get(rule, 0) + count
    mean_score = (
        round(sum(r.reader_load_score for r in reports) / len(reports), 2)
        if reports
        else 0.0
    )
    max_comp = max((r.max_complexity_observed for r in reports), default=0)
    max_nest = max((r.max_nesting_observed for r in reports), default=0)
    return verdict_counts, severity_counts, dict(sorted(rule_counts.items())), mean_score, max_comp, max_nest


def analyze_directory(
    path: str | Path,
    *,
    thresholds: UnslopThresholds | None = None,
    max_complexity: int | None = None,
    max_nesting: int | None = None,
    min_reader_load_score: float | None = None,
    skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
) -> DirectoryAuditReport:
    """Recursively audit all Python files under a directory with mstack 4-state verdict."""
    cfg = _resolve_thresholds(thresholds, max_complexity, max_nesting, min_reader_load_score)
    target_str = str(path)
    if is_fw_t3_blocked_path(target_str):
        return _build_empty_directory_report(
            target_str,
            Verdict.BLOCKED,
            f"FW-T3 Hard Context Firewall blocked directory '{target_str}'.",
            cfg,
        )

    root = Path(path)
    if not root.exists() or not root.is_dir():
        return _build_empty_directory_report(
            target_str,
            Verdict.NOT_VERIFIED,
            f"Target directory does not exist: '{target_str}'.",
            cfg,
        )

    reports: list[FileAuditReport] = []
    for py_file in _discover_python_files(root, skip_dirs):
        rel_label = str(py_file.relative_to(root)).replace("\\", "/")
        try:
            source = py_file.read_text(encoding="utf-8")
            reports.append(analyze_python_source(source, filename=rel_label, thresholds=cfg))
        except (OSError, UnicodeDecodeError) as exc:
            reports.append(
                _build_non_analyzed_report(
                    target=rel_label,
                    verdict=Verdict.NOT_VERIFIED,
                    reason=f"Could not read UTF-8 source: {exc}",
                    thresholds=cfg,
                )
            )

    verdict, reason = _aggregate_directory_verdict(reports)
    verdict_counts, severity_counts, sorted_rules, mean_score, max_comp, max_nest = (
        _merge_directory_stats(reports)
    )
    passed = verdict is Verdict.PASS
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target": target_str,
        "verdict": verdict.value,
        "passed": passed,
        "reader_load_score": mean_score,
        "thresholds": cfg.to_dict(),
        "files_scanned": len(reports),
        "verdict_counts": verdict_counts,
        "severity_counts": severity_counts,
        "rule_counts": sorted_rules,
        "max_complexity_observed": max_comp,
        "max_nesting_observed": max_nest,
        "file_reports": [r.to_dict() for r in reports],
        "reason": reason,
    }
    return DirectoryAuditReport(
        schema_version=SCHEMA_VERSION,
        target=target_str,
        verdict=verdict.value,
        passed=passed,
        reader_load_score=mean_score,
        thresholds=cfg.to_dict(),
        files_scanned=len(reports),
        verdict_counts=verdict_counts,
        severity_counts=severity_counts,
        rule_counts=sorted_rules,
        max_complexity_observed=max_comp,
        max_nesting_observed=max_nest,
        file_reports=tuple(reports),
        reason=reason,
        audit_sha256=compute_audit_sha256(payload),
    )


# ---------------------------------------------------------------------------
# Self-Contained Demo & CLI
# ---------------------------------------------------------------------------


_DEMO_CLEAN_SOURCE = '''"""Clean module adhering to pstack minimize-reader-load."""
from __future__ import annotations


def clamp_score(value: float, low: float = 0.0, high: float = 100.0) -> float:
    """Bound a numeric score inside [low, high]."""
    if value < low:
        return low
    if value > high:
        return high
    return value
'''

_DEMO_SLOPPY_SOURCE = '''"""Synthetic slop fixture exercising every AST unslop rule."""
import os
import json


def compute_base(x: int) -> int:
    return x * 2


def passthrough_wrapper(x: int) -> int:
    return compute_base(x)


def overly_complex_and_nested(items: list[int], flag: bool) -> int:
    total = 0
    for item in items:
        if item > 0:
            for step in range(item):
                if step % 2 == 0:
                    while step > 10:
                        if flag and step > 20 or step == 15:
                            total += step
                        step -= 1
    try:
        total += sum(v for v in items if v > 0 and v < 100)
    except:
        pass
    return total
    unreachable_value = total + 1
'''

_DEMO_BROKEN_SOURCE = "def broken(:\n    pass\n"


def run_demo(thresholds: UnslopThresholds | None = None) -> dict[str, Any]:
    """Run deterministic 4-state demonstration across PASS/FAIL/NOT_VERIFIED/BLOCKED."""
    cfg = thresholds or UnslopThresholds(max_complexity=8, max_nesting=4)
    clean_report = analyze_python_source(
        _DEMO_CLEAN_SOURCE, filename="demo_clean.py", thresholds=cfg
    )
    sloppy_report = analyze_python_source(
        _DEMO_SLOPPY_SOURCE, filename="demo_sloppy.py", thresholds=cfg
    )
    broken_report = analyze_python_source(
        _DEMO_BROKEN_SOURCE, filename="demo_syntax_error.py", thresholds=cfg
    )
    blocked_report = analyze_file(
        ".shadow/vault.db", thresholds=cfg  # scanner:ignore
    )

    states = [
        clean_report.verdict,
        sloppy_report.verdict,
        broken_report.verdict,
        blocked_report.verdict,
    ]
    demo_ok = (
        clean_report.verdict == Verdict.PASS.value
        and clean_report.passed is True
        and sloppy_report.verdict == Verdict.FAIL.value
        and sloppy_report.passed is False
        and broken_report.verdict == Verdict.NOT_VERIFIED.value
        and broken_report.passed is False
        and blocked_report.verdict == Verdict.BLOCKED.value
        and blocked_report.passed is False
    )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "mode": "demo",
        "demo_ok": demo_ok,
        "verdict_states_exercised": states,
        "thresholds": cfg.to_dict(),
        "cases": {
            "clean": clean_report.to_dict(),
            "sloppy": sloppy_report.to_dict(),
            "syntax_error": broken_report.to_dict(),
            "fw_t3_blocked": blocked_report.to_dict(),
        },
    }
    payload["audit_sha256"] = compute_audit_sha256(payload)
    return payload


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for dev_stack_unslop."""
    parser = argparse.ArgumentParser(
        description=(
            "Pure-Python AST code-quality, complexity, and reader-load auditor "
            "(pstack/astack/mstack)."
        )
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run self-contained 4-state (PASS/FAIL/NOT_VERIFIED/BLOCKED) demo.",
    )
    parser.add_argument(
        "--scan",
        type=str,
        default=None,
        help="Path to a Python file or directory to audit.",
    )
    parser.add_argument(
        "--max-complexity",
        type=int,
        default=15,
        help="Maximum allowed McCabe cyclomatic complexity per function (default: 15).",
    )
    parser.add_argument(
        "--max-nesting",
        type=int,
        default=5,
        help="Maximum allowed control-flow nesting depth per function (default: 5).",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=70.0,
        help="Minimum passing reader-load score 0-100 (default: 70.0).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with status 1 on FAIL, BLOCKED, or NOT_VERIFIED.",
    )
    return parser


def _format_human_summary(data: dict[str, Any]) -> str:
    if data.get("mode") == "demo":
        lines = [
            f"[{SCHEMA_VERSION}] Demo OK={data['demo_ok']} sha256={data['audit_sha256'][:16]}"
        ]
        for label, case in data["cases"].items():
            lines.append(
                f"  - {label}: verdict={case['verdict']} "
                f"score={case['reader_load_score']} findings={len(case['findings'])}"
            )
        return "\n".join(lines)

    header = (
        f"[{SCHEMA_VERSION}] target={data['target']} verdict={data['verdict']} "
        f"score={data['reader_load_score']} sha256={data['audit_sha256'][:16]}"
    )
    return f"{header}\n{data['reason']}"


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for dev_stack_unslop."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    thresholds = UnslopThresholds(
        max_complexity=args.max_complexity,
        max_nesting=args.max_nesting,
        min_reader_load_score=args.min_score,
    )

    if args.demo:
        result = run_demo()
        output = json.dumps(result, indent=2) if args.json else _format_human_summary(result)
        print(output)
        if args.strict and not result["demo_ok"]:
            return 1
        return 0

    if args.scan is None:
        parser.print_help()
        return 2

    target = Path(args.scan)
    if is_fw_t3_blocked_path(target):
        report: FileAuditReport | DirectoryAuditReport = analyze_file(
            target, thresholds=thresholds
        )
    elif target.is_dir():
        report = analyze_directory(target, thresholds=thresholds)
    else:
        report = analyze_file(target, thresholds=thresholds)

    data = report.to_dict()
    output = json.dumps(data, indent=2) if args.json else _format_human_summary(data)
    print(output)
    if args.strict and report.verdict != Verdict.PASS.value:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
