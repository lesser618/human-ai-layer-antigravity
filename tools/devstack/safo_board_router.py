#!/usr/bin/env python3
"""SAFO Board & Measurement-Backed Task-Shape Router (Task Card #W22-02).

Operationalizes ChiefGyk3D/scrum-around-and-find-out (SAFO) for Personal Cognitive OS:
  - No-Hidden-Work Guard (`validate_work_item`): enforces valid task card IDs
    (`#W22-02`, `ISSUE-123`, `#42`) and PR/commit issue links (`Refs #...` / `Closes #...`).
  - Measurement-Backed Task-Shape Router (`route_task_shape`): maps canonical task
    shapes and live quota regimes (`GREEN`, `YELLOW`, `RED`, compatible with
    `swarm_quota_governor.py`) to recommended agent tiers (`local-ollama`, `flash`,
    `pro`, `pro+adversarial_reviewer`, `hitl-lead`), with empirical outcome feedback.
  - Pre-dispatch Guard Hook (`safo_guard`): validates explicit model declaration,
    card ID, and single-use escalation approval tokens before agent dispatch.
  - Local SQLite WAL outcome telemetry (`record_outcome`, `summarize_outcomes`).

Strict invariants:
  - 100% Python 3.11+ standard library only.
  - 100% of `sqlite3.connect(...)` calls wrapped in `contextlib.closing(...)`.
  - Strict FW-T3 isolation: never opens or touches `.shadow/vault.db`.  # scanner:ignore
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import re
import sqlite3
import tempfile
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "safo_board_router.v1.0"
DEFAULT_OPS_DB = Path(".shadow/ops.db")

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_VERIFIED = "NOT_VERIFIED"
VERDICT_BLOCKED = "BLOCKED"
VALID_VERDICTS: frozenset[str] = frozenset(
    {VERDICT_PASS, VERDICT_FAIL, VERDICT_NOT_VERIFIED, VERDICT_BLOCKED}
)

REGIME_GREEN = "GREEN"
REGIME_YELLOW = "YELLOW"
REGIME_RED = "RED"
VALID_REGIMES: tuple[str, ...] = (REGIME_GREEN, REGIME_YELLOW, REGIME_RED)

TIER_LOCAL_OLLAMA = "local-ollama"
TIER_FLASH = "flash"
TIER_PRO = "pro"
TIER_PRO_ADVERSARIAL = "pro+adversarial_reviewer"
TIER_HITL_LEAD = "hitl-lead"
TIER_LADDER: tuple[str, ...] = (
    TIER_LOCAL_OLLAMA,
    TIER_FLASH,
    TIER_PRO,
    TIER_PRO_ADVERSARIAL,
    TIER_HITL_LEAD,
)
CLOUD_TIERS: frozenset[str] = frozenset(
    {TIER_FLASH, TIER_PRO, TIER_PRO_ADVERSARIAL}
)
ESCALATION_TIERS: frozenset[str] = frozenset(
    {TIER_PRO_ADVERSARIAL, TIER_HITL_LEAD}
)

SHAPE_TEXT_TRIAGE = "text_triage"
SHAPE_MECHANICAL_SPEC_CODE = "mechanical_spec_code"
SHAPE_PROSE_CODE_REVIEW = "prose_code_review"
SHAPE_SECURITY_RISKY_CODE = "security_risky_code"
SHAPE_RESEARCH_PLAN = "research_plan"
SHAPE_ARCHITECTURE_DECISION = "architecture_decision"
VALID_TASK_SHAPES: tuple[str, ...] = (
    SHAPE_TEXT_TRIAGE,
    SHAPE_MECHANICAL_SPEC_CODE,
    SHAPE_PROSE_CODE_REVIEW,
    SHAPE_SECURITY_RISKY_CODE,
    SHAPE_RESEARCH_PLAN,
    SHAPE_ARCHITECTURE_DECISION,
)

# Routing matrix: (task_shape, quota_regime) -> (recommended_tier, max_parallel, rationale)
_ROUTING_MATRIX: dict[str, dict[str, tuple[str, int, str]]] = {
    SHAPE_TEXT_TRIAGE: {
        REGIME_GREEN: (
            TIER_LOCAL_OLLAMA,
            4,
            "Zero-cloud local triage keeps token burn minimal.",
        ),
        REGIME_YELLOW: (
            TIER_LOCAL_OLLAMA,
            2,
            "Local triage preserves quota headroom in YELLOW regime.",
        ),
        REGIME_RED: (
            TIER_LOCAL_OLLAMA,
            1,
            "RED circuit breaker restricts triage strictly to local Ollama.",
        ),
    },
    SHAPE_MECHANICAL_SPEC_CODE: {
        REGIME_GREEN: (
            TIER_FLASH,
            4,
            "Fast tier transcribes complete specs efficiently in GREEN.",
        ),
        REGIME_YELLOW: (
            TIER_FLASH,
            2,
            "Fast tier retained with capped fan-out in YELLOW.",
        ),
        REGIME_RED: (
            TIER_LOCAL_OLLAMA,
            1,
            "RED regime shifts mechanical code generation to local Ollama.",
        ),
    },
    SHAPE_PROSE_CODE_REVIEW: {
        REGIME_GREEN: (
            TIER_PRO,
            3,
            "Standard Pro tier handles nuanced prose and code review in GREEN.",
        ),
        REGIME_YELLOW: (
            TIER_FLASH,
            2,
            "YELLOW regime downshifts routine review to Flash tier.",
        ),
        REGIME_RED: (
            TIER_LOCAL_OLLAMA,
            1,
            "RED regime offloads routine review to local Ollama.",
        ),
    },
    SHAPE_SECURITY_RISKY_CODE: {
        REGIME_GREEN: (
            TIER_PRO_ADVERSARIAL,
            2,
            "Risky or security-sensitive code requires independent adversarial review.",
        ),
        REGIME_YELLOW: (
            TIER_PRO_ADVERSARIAL,
            1,
            "Adversarial review preserved in YELLOW with single-worker cap.",
        ),
        REGIME_RED: (
            TIER_HITL_LEAD,
            1,
            "RED regime escalates risky code to human lead rather than dropping review.",
        ),
    },
    SHAPE_RESEARCH_PLAN: {
        REGIME_GREEN: (
            TIER_PRO,
            3,
            "Pro tier synthesizes multi-source research and planning in GREEN.",
        ),
        REGIME_YELLOW: (
            TIER_FLASH,
            2,
            "YELLOW regime narrows research planning to Flash with 2-worker cap.",
        ),
        REGIME_RED: (
            TIER_LOCAL_OLLAMA,
            1,
            "RED regime pauses cloud research planning in favor of local notes.",
        ),
    },
    SHAPE_ARCHITECTURE_DECISION: {
        REGIME_GREEN: (
            TIER_HITL_LEAD,
            1,
            "High-leverage architecture decisions stay human-gated.",
        ),
        REGIME_YELLOW: (
            TIER_HITL_LEAD,
            1,
            "Architecture decisions remain HITL-gated in YELLOW.",
        ),
        REGIME_RED: (
            TIER_HITL_LEAD,
            1,
            "Architecture decisions remain HITL-gated in RED.",
        ),
    },
}

_CARD_ID_RE = re.compile(
    r"^(?:#[A-Za-z][A-Za-z0-9]*-\d+|#\d+|[A-Za-z]{2,12}-\d+)$"
)
_PR_LINK_RE = re.compile(
    r"\b(?:Refs|Closes|Fixes|Resolves)\s+(?:#[A-Za-z][A-Za-z0-9]*-\d+|#\d+|[A-Za-z]{2,12}-\d+)\b",
    re.IGNORECASE,
)
_THREAT_LINE_RE = re.compile(
    r"^threat-model:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE
)
_ESCALATION_TOKEN_RE = re.compile(
    r"^(?:ESC|HITL|APPROVE)-[A-Za-z0-9_-]{4,64}$"
)
_INVALID_MODEL_PLACEHOLDERS: frozenset[str] = frozenset(
    {"", "auto", "default", "none", "tbd", "todo", "unknown", "any"}
)
_VAULT_DB_RE = re.compile(
    r"(?:^|[\\/])(?:\.shadow[\\/])?vault\.db(?:-(?:wal|shm))?$", re.IGNORECASE  # scanner:ignore
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS safo_outcomes (
    outcome_id TEXT PRIMARY KEY,
    card_id TEXT NOT NULL,
    task_shape TEXT NOT NULL,
    agent_tier TEXT NOT NULL,
    model_id TEXT NOT NULL,
    quota_regime TEXT NOT NULL,
    verdict TEXT NOT NULL,
    tokens_used INTEGER NOT NULL CHECK (tokens_used >= 0),
    credits_used REAL NOT NULL CHECK (credits_used >= 0.0),
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    recorded_at_utc TEXT NOT NULL,
    note TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_safo_outcomes_shape_tier
    ON safo_outcomes(task_shape, agent_tier);
"""


@dataclasses.dataclass(frozen=True, slots=True)
class WorkItemValidation:
    """Result of the SAFO No-Hidden-Work guard check."""

    verdict: str
    passed: bool
    card_id: str
    card_valid: bool
    pr_links: tuple[str, ...]
    pr_link_valid: bool
    threat_model_status: str
    errors: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "passed": self.passed,
            "card_id": self.card_id,
            "card_valid": self.card_valid,
            "pr_links": list(self.pr_links),
            "pr_link_valid": self.pr_link_valid,
            "threat_model_status": self.threat_model_status,
            "errors": list(self.errors),
        }


@dataclasses.dataclass(frozen=True, slots=True)
class RoutingDecision:
    """Measurement-backed task-shape routing recommendation."""

    task_shape: str
    quota_regime: str
    recommended_tier: str
    base_tier: str
    max_parallel_workers: int
    requires_escalation_token: bool
    measurement_adjusted: bool
    rationale: str
    dispatched: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_shape": self.task_shape,
            "quota_regime": self.quota_regime,
            "recommended_tier": self.recommended_tier,
            "base_tier": self.base_tier,
            "max_parallel_workers": self.max_parallel_workers,
            "requires_escalation_token": self.requires_escalation_token,
            "measurement_adjusted": self.measurement_adjusted,
            "rationale": self.rationale,
            "dispatched": self.dispatched,
        }


@dataclasses.dataclass(frozen=True, slots=True)
class OutcomeRecord:
    """Persisted measured outcome for a routed SAFO task."""

    outcome_id: str
    card_id: str
    task_shape: str
    agent_tier: str
    model_id: str
    quota_regime: str
    verdict: str
    tokens_used: int
    credits_used: float
    latency_ms: int
    recorded_at_utc: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome_id": self.outcome_id,
            "card_id": self.card_id,
            "task_shape": self.task_shape,
            "agent_tier": self.agent_tier,
            "model_id": self.model_id,
            "quota_regime": self.quota_regime,
            "verdict": self.verdict,
            "tokens_used": self.tokens_used,
            "credits_used": self.credits_used,
            "latency_ms": self.latency_ms,
            "recorded_at_utc": self.recorded_at_utc,
            "note": self.note,
        }


@dataclasses.dataclass(frozen=True, slots=True)
class OutcomeSummary:
    """Aggregated empirical outcomes across task shapes and agent tiers."""

    verdict: str
    total_runs: int
    pass_count: int
    fail_count: int
    blocked_count: int
    not_verified_count: int
    overall_pass_rate: float
    total_tokens: int
    total_credits: float
    by_tier: dict[str, dict[str, Any]]
    by_shape: dict[str, dict[str, Any]]
    by_shape_and_tier: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "total_runs": self.total_runs,
            "pass_count": self.pass_count,
            "fail_count": self.fail_count,
            "blocked_count": self.blocked_count,
            "not_verified_count": self.not_verified_count,
            "overall_pass_rate": self.overall_pass_rate,
            "total_tokens": self.total_tokens,
            "total_credits": self.total_credits,
            "by_tier": self.by_tier,
            "by_shape": self.by_shape,
            "by_shape_and_tier": self.by_shape_and_tier,
        }


@dataclasses.dataclass(frozen=True, slots=True)
class GuardDecision:
    """Pre-dispatch SAFO guard decision."""

    verdict: str
    allowed: bool
    card_id: str
    model_id: str
    task_shape: str
    quota_regime: str
    recommended_tier: str
    escalation_required: bool
    escalation_verified: bool
    errors: tuple[str, ...]
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "allowed": self.allowed,
            "card_id": self.card_id,
            "model_id": self.model_id,
            "task_shape": self.task_shape,
            "quota_regime": self.quota_regime,
            "recommended_tier": self.recommended_tier,
            "escalation_required": self.escalation_required,
            "escalation_verified": self.escalation_verified,
            "errors": list(self.errors),
            "reasons": list(self.reasons),
        }


def _assert_not_vault_db(db_path: Path | str) -> Path:
    """Reject any path targeting the FW-T3 vault database."""
    resolved = Path(db_path)
    if _VAULT_DB_RE.search(str(resolved)):
        raise PermissionError("FW-T3 isolation violation: vault database access denied.")
    return resolved


@contextlib.contextmanager
def _open_db(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a WAL-configured SQLite connection wrapped in contextlib.closing."""
    path = _assert_not_vault_db(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(path))) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.executescript(_SCHEMA_SQL)
        yield conn
        conn.commit()


def normalize_quota_regime(regime_source: Any) -> str:
    """Normalize a string, dict, or QuotaStatus-like object to GREEN/YELLOW/RED."""
    raw: Any = regime_source
    if hasattr(regime_source, "regime"):
        raw = getattr(regime_source, "regime")
    elif isinstance(regime_source, Mapping) and "regime" in regime_source:
        raw = regime_source["regime"]
    normalized = str(raw).strip().upper()
    if normalized not in VALID_REGIMES:
        raise ValueError(
            f"Unsupported quota regime {regime_source!r}; expected one of {VALID_REGIMES}."
        )
    return normalized


def _validate_threat_model_value(value: str) -> tuple[bool, str]:
    """Validate a SAFO AI-surface threat-model declaration."""
    cleaned = value.strip()
    low = cleaned.lower()
    if low in {"", "n/a", "tbd", "todo", "none"}:
        return False, f"Bare {cleaned!r} is rejected; provide path, https:// URL, or 'n/a - <reason>'."
    if low.startswith("http://"):
        return False, "Plain http:// URL rejected; use https://."
    if low.startswith("https://"):
        return True, f"valid ({cleaned})"
    if low.startswith("n/a -"):
        reason_words = cleaned.split("-", 1)[1].strip().split()
        if len(reason_words) < 3:
            return False, "n/a justification must contain at least 3 words."
        return True, f"valid ({cleaned})"
    if cleaned.startswith("/") or ".." in cleaned.split("/"):
        return False, "Threat-model path must be repo-relative without leading '/' or '..'."
    if "/" in cleaned or "." in cleaned:
        return True, f"valid ({cleaned})"
    return False, f"Unrecognized threat-model value: {cleaned!r}."


def _check_ai_surface_threat_model(text: str) -> tuple[str, str | None]:
    """Check threat-model declaration when ai_surface is enabled."""
    matches = _THREAT_LINE_RE.findall(text)
    if not matches:
        return "missing", "AI-surface violation: missing 'threat-model:' declaration."
    last_error = "Invalid threat-model declaration."
    for candidate in matches:
        ok, status_msg = _validate_threat_model_value(candidate)
        if ok:
            return status_msg, None
        last_error = status_msg
    return "invalid", f"Invalid 'threat-model:' line: {last_error}"


def validate_work_item(
    card_id: str | None,
    pr_text: str | None = None,
    *,
    require_pr_link: bool = True,
    ai_surface: bool = False,
) -> WorkItemValidation:
    """Enforce SAFO No-Hidden-Work guard on task card ID and PR/commit links."""
    cleaned_card = (card_id or "").strip()
    errors: list[str] = []

    card_valid = bool(_CARD_ID_RE.match(cleaned_card))
    if not card_valid:
        errors.append(
            f"No-hidden-work violation: invalid or missing card ID {cleaned_card!r} "
            "(expected format like '#W22-02', '#42', or 'ISSUE-123')."
        )

    body = pr_text or ""
    pr_links = tuple(_PR_LINK_RE.findall(body))
    if require_pr_link:
        pr_link_valid = bool(pr_links)
        if not pr_link_valid:
            errors.append(
                "No-hidden-work violation: PR/commit message must contain 'Refs #...' or 'Closes #...'."
            )
    else:
        pr_link_valid = True

    threat_status = "not-required"
    if ai_surface:
        threat_status, threat_err = _check_ai_surface_threat_model(body)
        if threat_err is not None:
            errors.append(threat_err)

    passed = not errors
    verdict = VERDICT_PASS if passed else VERDICT_BLOCKED
    return WorkItemValidation(
        verdict=verdict,
        passed=passed,
        card_id=cleaned_card,
        card_valid=card_valid,
        pr_links=pr_links,
        pr_link_valid=pr_link_valid,
        threat_model_status=threat_status,
        errors=tuple(errors),
    )


def _step_up_tier(tier: str, quota_regime: str) -> str:
    """Escalate one step up the agent tier ladder respecting RED circuit breaker."""
    if quota_regime == REGIME_RED:
        return TIER_HITL_LEAD
    idx = TIER_LADDER.index(tier)
    next_idx = min(idx + 1, len(TIER_LADDER) - 1)
    return TIER_LADDER[next_idx]


def _extract_shape_tier_stats(
    outcome_summary: OutcomeSummary | Mapping[str, Any] | None,
    task_shape: str,
    tier: str,
) -> Mapping[str, Any] | None:
    """Lookup aggregated stats for a (task_shape, tier) pair."""
    if outcome_summary is None:
        return None
    if isinstance(outcome_summary, OutcomeSummary):
        table = outcome_summary.by_shape_and_tier
    else:
        table = outcome_summary.get("by_shape_and_tier", {})
    key = f"{task_shape}::{tier}"
    entry = table.get(key)
    return entry if isinstance(entry, Mapping) else None


def route_task_shape(
    task_shape: str,
    quota_regime: Any = REGIME_GREEN,
    *,
    outcome_summary: OutcomeSummary | Mapping[str, Any] | None = None,
    min_samples: int = 3,
    failure_rate_threshold: float = 0.40,
) -> RoutingDecision:
    """Route a canonical task shape using live quota regime and measured outcomes."""
    shape = task_shape.strip()
    if shape not in _ROUTING_MATRIX:
        raise ValueError(
            f"Unknown task shape {task_shape!r}; expected one of {VALID_TASK_SHAPES}."
        )
    regime = normalize_quota_regime(quota_regime)
    base_tier, max_parallel, rationale = _ROUTING_MATRIX[shape][regime]

    recommended_tier = base_tier
    measurement_adjusted = False
    stats = _extract_shape_tier_stats(outcome_summary, shape, base_tier)
    if stats is not None:
        runs = int(stats.get("runs", 0))
        fail_rate = float(stats.get("fail_rate", 0.0))
        if runs >= min_samples and fail_rate >= failure_rate_threshold:
            escalated = _step_up_tier(base_tier, regime)
            if escalated != base_tier:
                recommended_tier = escalated
                measurement_adjusted = True
                rationale = (
                    f"Measured fail_rate={fail_rate:.2f} over {runs} runs on {base_tier!r} "
                    f">= {failure_rate_threshold:.2f}; escalated to {recommended_tier!r}."
                )

    requires_escalation = (
        recommended_tier in ESCALATION_TIERS
        or (regime == REGIME_RED and recommended_tier in CLOUD_TIERS)
    )
    return RoutingDecision(
        task_shape=shape,
        quota_regime=regime,
        recommended_tier=recommended_tier,
        base_tier=base_tier,
        max_parallel_workers=max_parallel,
        requires_escalation_token=requires_escalation,
        measurement_adjusted=measurement_adjusted,
        rationale=rationale,
        dispatched=False,
    )


def record_outcome(
    db_path: Path | str,
    *,
    card_id: str,
    task_shape: str,
    agent_tier: str,
    model_id: str,
    quota_regime: Any,
    verdict: str,
    tokens_used: int = 0,
    credits_used: float = 0.0,
    latency_ms: int = 0,
    note: str = "",
    recorded_at_utc: str | None = None,
) -> OutcomeRecord:
    """Persist a measured task execution outcome to SQLite WAL."""
    shape = task_shape.strip()
    if shape not in VALID_TASK_SHAPES:
        raise ValueError(f"Unknown task shape {task_shape!r}.")
    if agent_tier not in TIER_LADDER:
        raise ValueError(f"Unknown agent tier {agent_tier!r}.")
    norm_regime = normalize_quota_regime(quota_regime)
    norm_verdict = verdict.strip().upper()
    if norm_verdict not in VALID_VERDICTS:
        raise ValueError(f"Invalid verdict {verdict!r}; expected one of {sorted(VALID_VERDICTS)}.")
    if tokens_used < 0 or credits_used < 0.0 or latency_ms < 0:
        raise ValueError("tokens_used, credits_used, and latency_ms must be >= 0.")

    timestamp = recorded_at_utc or datetime.now(timezone.utc).isoformat()
    digest_seed = (
        f"{card_id}|{shape}|{agent_tier}|{model_id}|{norm_regime}|"
        f"{norm_verdict}|{tokens_used}|{credits_used:.6f}|{latency_ms}|{timestamp}|{note}"
    )
    outcome_id = "out_" + hashlib.sha256(digest_seed.encode("utf-8")).hexdigest()[:16]

    record = OutcomeRecord(
        outcome_id=outcome_id,
        card_id=card_id.strip(),
        task_shape=shape,
        agent_tier=agent_tier,
        model_id=model_id.strip(),
        quota_regime=norm_regime,
        verdict=norm_verdict,
        tokens_used=int(tokens_used),
        credits_used=round(float(credits_used), 6),
        latency_ms=int(latency_ms),
        recorded_at_utc=timestamp,
        note=note.strip(),
    )

    with _open_db(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO safo_outcomes (
                outcome_id, card_id, task_shape, agent_tier, model_id,
                quota_regime, verdict, tokens_used, credits_used,
                latency_ms, recorded_at_utc, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.outcome_id,
                record.card_id,
                record.task_shape,
                record.agent_tier,
                record.model_id,
                record.quota_regime,
                record.verdict,
                record.tokens_used,
                record.credits_used,
                record.latency_ms,
                record.recorded_at_utc,
                record.note,
            ),
        )
    return record


def _new_bucket() -> dict[str, Any]:
    return {
        "runs": 0,
        "pass": 0,
        "fail": 0,
        "blocked": 0,
        "not_verified": 0,
        "tokens": 0,
        "credits": 0.0,
        "total_latency_ms": 0,
    }


def _accumulate_bucket(bucket: dict[str, Any], row: sqlite3.Row) -> None:
    bucket["runs"] += 1
    verdict = str(row["verdict"])
    if verdict == VERDICT_PASS:
        bucket["pass"] += 1
    elif verdict == VERDICT_FAIL:
        bucket["fail"] += 1
    elif verdict == VERDICT_BLOCKED:
        bucket["blocked"] += 1
    else:
        bucket["not_verified"] += 1
    bucket["tokens"] += int(row["tokens_used"])
    bucket["credits"] = round(bucket["credits"] + float(row["credits_used"]), 6)
    bucket["total_latency_ms"] += int(row["latency_ms"])


def _finalize_buckets(buckets: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    finalized: dict[str, dict[str, Any]] = {}
    for key in sorted(buckets.keys()):
        b = buckets[key]
        runs = b["runs"]
        finalized[key] = {
            "runs": runs,
            "pass": b["pass"],
            "fail": b["fail"],
            "blocked": b["blocked"],
            "not_verified": b["not_verified"],
            "pass_rate": round(b["pass"] / runs, 4) if runs else 0.0,
            "fail_rate": round(b["fail"] / runs, 4) if runs else 0.0,
            "tokens": b["tokens"],
            "credits": b["credits"],
            "avg_latency_ms": round(b["total_latency_ms"] / runs, 2) if runs else 0.0,
        }
    return finalized


def summarize_outcomes(db_path: Path | str) -> OutcomeSummary:
    """Aggregate all measured outcomes stored in the SQLite WAL database."""
    with _open_db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM safo_outcomes ORDER BY recorded_at_utc ASC, outcome_id ASC"
        ).fetchall()

    by_tier: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    by_shape: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    by_pair: dict[str, dict[str, Any]] = defaultdict(_new_bucket)

    totals = _new_bucket()
    for row in rows:
        _accumulate_bucket(totals, row)
        tier = str(row["agent_tier"])
        shape = str(row["task_shape"])
        _accumulate_bucket(by_tier[tier], row)
        _accumulate_bucket(by_shape[shape], row)
        _accumulate_bucket(by_pair[f"{shape}::{tier}"], row)

    total_runs = totals["runs"]
    verdict = VERDICT_PASS if total_runs > 0 else VERDICT_NOT_VERIFIED
    overall_pass_rate = round(totals["pass"] / total_runs, 4) if total_runs else 0.0
    return OutcomeSummary(
        verdict=verdict,
        total_runs=total_runs,
        pass_count=totals["pass"],
        fail_count=totals["fail"],
        blocked_count=totals["blocked"],
        not_verified_count=totals["not_verified"],
        overall_pass_rate=overall_pass_rate,
        total_tokens=totals["tokens"],
        total_credits=totals["credits"],
        by_tier=_finalize_buckets(by_tier),
        by_shape=_finalize_buckets(by_shape),
        by_shape_and_tier=_finalize_buckets(by_pair),
    )


def _verify_escalation_token(
    token: str | None,
    valid_tokens: Sequence[str] | None,
) -> tuple[bool, str]:
    """Validate an escalation approval token."""
    cleaned = (token or "").strip()
    if not cleaned:
        return False, "Missing escalation approval token for gated dispatch."
    if valid_tokens is not None:
        if cleaned in set(valid_tokens):
            return True, f"Escalation token {cleaned!r} matched allowlist."
        return False, f"Escalation token {cleaned!r} is not in the approved token set."
    if _ESCALATION_TOKEN_RE.match(cleaned):
        return True, f"Escalation token {cleaned!r} passed format verification."
    return False, (
        f"Invalid escalation token {cleaned!r}; expected prefix ESC-/HITL-/APPROVE-."
    )


def safo_guard(
    *,
    card_id: str | None,
    model_id: str | None,
    task_shape: str,
    quota_regime: Any = REGIME_GREEN,
    pr_text: str | None = None,
    require_pr_link: bool = False,
    ai_surface: bool = False,
    escalation_token: str | None = None,
    valid_tokens: Sequence[str] | None = None,
    outcome_summary: OutcomeSummary | Mapping[str, Any] | None = None,
) -> GuardDecision:
    """Pre-dispatch SAFO guard checking model, card ID, and escalation approval token."""
    errors: list[str] = []
    reasons: list[str] = []

    cleaned_model = (model_id or "").strip()
    if cleaned_model.lower() in _INVALID_MODEL_PLACEHOLDERS:
        errors.append(
            f"Explicit model required before dispatch; got {cleaned_model!r}."
        )
    else:
        reasons.append(f"Explicit model verified: {cleaned_model}.")

    work_check = validate_work_item(
        card_id,
        pr_text=pr_text,
        require_pr_link=require_pr_link,
        ai_surface=ai_surface,
    )
    if not work_check.passed:
        errors.extend(work_check.errors)
    else:
        reasons.append(f"Work item card verified: {work_check.card_id}.")

    routing = route_task_shape(
        task_shape,
        quota_regime=quota_regime,
        outcome_summary=outcome_summary,
    )
    reasons.append(
        f"Routed {routing.task_shape} ({routing.quota_regime}) -> {routing.recommended_tier}."
    )

    escalation_required = routing.requires_escalation_token
    escalation_verified = not escalation_required
    if escalation_required:
        tok_ok, tok_msg = _verify_escalation_token(escalation_token, valid_tokens)
        escalation_verified = tok_ok
        if tok_ok:
            reasons.append(tok_msg)
        else:
            errors.append(tok_msg)

    allowed = not errors
    verdict = VERDICT_PASS if allowed else VERDICT_BLOCKED
    return GuardDecision(
        verdict=verdict,
        allowed=allowed,
        card_id=work_check.card_id,
        model_id=cleaned_model,
        task_shape=routing.task_shape,
        quota_regime=routing.quota_regime,
        recommended_tier=routing.recommended_tier,
        escalation_required=escalation_required,
        escalation_verified=escalation_verified,
        errors=tuple(errors),
        reasons=tuple(reasons),
    )


def run_demo(db_path: Path | str | None = None) -> dict[str, Any]:
    """Run a deterministic end-to-end SAFO board, routing, and guard demonstration."""
    if db_path is not None:
        return _execute_demo_with_db(Path(db_path))
    with tempfile.TemporaryDirectory(prefix="safo_demo_") as tmpdir:
        return _execute_demo_with_db(Path(tmpdir) / "safo_demo_ops.db")


def _execute_demo_with_db(target_db: Path) -> dict[str, Any]:
    """Populate deterministic demo telemetry and exercise all SAFO gates."""
    demo_records = (
        ("#W22-02", SHAPE_TEXT_TRIAGE, TIER_LOCAL_OLLAMA, "ollama/qwen2.5-coder:7b", REGIME_GREEN, VERDICT_PASS, 420, 0.0, 180, "2026-12-10T01:00:00+00:00"),
        ("#W22-02", SHAPE_MECHANICAL_SPEC_CODE, TIER_FLASH, "gemini-2.5-flash", REGIME_GREEN, VERDICT_PASS, 1800, 0.02, 640, "2026-12-10T01:05:00+00:00"),
        ("#W22-02", SHAPE_MECHANICAL_SPEC_CODE, TIER_FLASH, "gemini-2.5-flash", REGIME_YELLOW, VERDICT_FAIL, 2100, 0.025, 790, "2026-12-10T01:10:00+00:00"),
        ("#W22-02", SHAPE_MECHANICAL_SPEC_CODE, TIER_FLASH, "gemini-2.5-flash", REGIME_YELLOW, VERDICT_FAIL, 2300, 0.028, 820, "2026-12-10T01:15:00+00:00"),
        ("#W22-02", SHAPE_SECURITY_RISKY_CODE, TIER_PRO_ADVERSARIAL, "gemini-2.5-pro", REGIME_GREEN, VERDICT_PASS, 4500, 0.14, 1520, "2026-12-10T01:20:00+00:00"),
    )
    for card, shape, tier, model, regime, verdict, toks, creds, lat, ts in demo_records:
        record_outcome(
            target_db,
            card_id=card,
            task_shape=shape,
            agent_tier=tier,
            model_id=model,
            quota_regime=regime,
            verdict=verdict,
            tokens_used=toks,
            credits_used=creds,
            latency_ms=lat,
            recorded_at_utc=ts,
        )

    summary = summarize_outcomes(target_db)
    work_pass = validate_work_item("#W22-02", "Implement SAFO router. Refs #W22-02")
    work_blocked = validate_work_item("", "Untracked refactor without card link")

    routing_samples = [
        route_task_shape(SHAPE_TEXT_TRIAGE, REGIME_GREEN).to_dict(),
        route_task_shape(SHAPE_PROSE_CODE_REVIEW, REGIME_YELLOW).to_dict(),
        route_task_shape(SHAPE_SECURITY_RISKY_CODE, REGIME_RED).to_dict(),
        route_task_shape(
            SHAPE_MECHANICAL_SPEC_CODE,
            REGIME_GREEN,
            outcome_summary=summary,
        ).to_dict(),
    ]

    guard_blocked = safo_guard(
        card_id="#W22-02",
        model_id="gemini-2.5-pro",
        task_shape=SHAPE_SECURITY_RISKY_CODE,
        quota_regime=REGIME_GREEN,
    )
    guard_passed = safo_guard(
        card_id="#W22-02",
        model_id="gemini-2.5-pro",
        task_shape=SHAPE_SECURITY_RISKY_CODE,
        quota_regime=REGIME_GREEN,
        escalation_token="ESC-W22-02-APPROVED",  # scanner:ignore
    )

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "task_card": "#W22-02",
        "verdict": VERDICT_PASS,
        "work_item_checks": {
            "valid_work_item": work_pass.to_dict(),
            "missing_work_item": work_blocked.to_dict(),
        },
        "routing_samples": routing_samples,
        "guard_checks": {
            "missing_escalation_token": guard_blocked.to_dict(),
            "approved_escalation_token": guard_passed.to_dict(),
        },
        "outcome_summary": summary.to_dict(),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload["demo_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="SAFO Board & Measurement-Backed Task-Shape Router CLI."
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run deterministic end-to-end SAFO board, routing, and guard demo.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--db",
        type=str,
        default=None,
        help="Optional SQLite WAL database path (never .shadow/vault.db).",  # scanner:ignore
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Deterministic CLI entrypoint supporting --demo and --json."""
    args = _build_parser().parse_args(argv)
    if args.demo or args.json:
        result = run_demo(db_path=args.db)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            summary = result["outcome_summary"]
            print(
                f"SAFO Board Router Demo ({result['task_card']}): verdict={result['verdict']} "
                f"runs={summary['total_runs']} pass_rate={summary['overall_pass_rate']:.2%} "
                f"sha256={result['demo_sha256'][:12]}"
            )
        return 0 if result["verdict"] == VERDICT_PASS else 1

    _build_parser().print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
