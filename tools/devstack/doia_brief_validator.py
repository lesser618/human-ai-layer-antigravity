#!/usr/bin/env python3
"""Department of Internal Arguments (DoIA v0.4.0) Brief & Adversarial Council Validator.

Operationalizes ChiefGyk3D/department-of-internal-arguments for Personal Cognitive OS
(SAFO Task Card #W22-01):
  - Separates canonical process roles from domain packs.
  - Validates AgentBrief contracts (model tier, explicit model, role, optional pack,
    owned paths, task card ID, done check, and 2-round fix cap).
  - Validates AgentReport headers, requiring an explicit ``MODEL:`` line matching the
    dispatched model and flagging ``MODEL_MISMATCH`` on drift.
  - Enforces independent ``adversarial_reviewer`` challenge on ``Tier >= 1`` or
    security-sensitive changes (``PASS`` vs ``BLOCKED``).

Strict invariants:
  - 100% Python 3.11+ standard library only, zero external dependencies.
  - Deterministic SHA-256 sealing with no wall-clock fields in digests.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import re
from enum import Enum
from typing import Any, Sequence

SCHEMA_VERSION = "doia_brief_validator.v1.0"
DOIA_VERSION = "0.4.0"

CANONICAL_PROCESS_ROLES: frozenset[str] = frozenset(
    {
        "implementer",
        "reviewer",
        "adversarial_reviewer",
        "transcriber",
    }
)

CANONICAL_DOMAIN_PACKS: frozenset[str] = frozenset(
    {
        "rust-core",
        "mfsu-lab",
        "perennial-quant",
        "robotics-cnc",
        "fw-t3-security",
        "swarm-infra",
        "workbench-ui",
    }
)

CANONICAL_MODEL_TIERS: frozenset[str] = frozenset(
    {
        "pro",
        "flash",
        "local-ollama",
    }
)

VALID_AUTONOMY_TIERS: frozenset[int] = frozenset({0, 1, 2})
MAX_FIX_ROUNDS = 2

_FORBIDDEN_MODEL_TOKENS: frozenset[str] = frozenset({"inherit", "auto", "default", "none"})
_TASK_CARD_RE = re.compile(r"^#?[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MODEL_LINE_RE = re.compile(r"(?m)^\s*MODEL:\s*(.+?)\s*$")
_CHALLENGE_HEADER_RE = re.compile(
    r"(?im)^\s*(?:CHALLENGE|COUNTER[-_ ]?EVIDENCE|REVIEW_TARGET|FINDING)\s*:\s*\S+"
)
_IMPLEMENTER_CHALLENGE_RE = re.compile(
    r"(?i)\bimplementer\b.{0,80}\b(?:challeng\w*|disagre\w*|review\w*|defect\w*|risk\w*|flaw\w*|block\w*)"
    r"|\b(?:challeng\w*|disagre\w*|review\w*|defect\w*|risk\w*|flaw\w*|block\w*)\b.{0,80}\bimplementer\b"
)


class Verdict(str, Enum):
    """Strict 4-state mstack verdict contract."""

    PASS = "PASS"
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT_VERIFIED"
    BLOCKED = "BLOCKED"


def _canonical_sha256(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical JSON."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def extract_reported_model(raw_text: str) -> str | None:
    """Extract the explicit ``MODEL:`` header value from a report body."""
    match = _MODEL_LINE_RE.search(raw_text)
    if match is None:
        return None
    value = match.group(1).strip()
    return value if value else None


def _report_challenges_implementer(report: AgentReport) -> bool:
    """Return True if an adversarial_reviewer report explicitly challenged implementer output."""
    if report.reviewed_implementer:
        return True
    if any(item.strip() for item in report.findings):
        return True
    if _CHALLENGE_HEADER_RE.search(report.raw_text):
        return True
    return bool(_IMPLEMENTER_CHALLENGE_RE.search(report.raw_text))


@dataclasses.dataclass(frozen=True)
class AgentBrief:
    """DoIA v0.4.0 structured subagent dispatch brief."""

    task_card_id: str
    role: str
    model_tier: str
    dispatched_model: str
    owned_paths: tuple[str, ...]
    done_check: str
    domain_pack: str | None = None
    autonomy_tier: int = 1
    security_sensitive: bool = False
    fix_round: int = 1

    def to_dict(self) -> dict[str, Any]:
        """Serialize brief to a JSON-compatible dictionary."""
        return {
            "task_card_id": self.task_card_id,
            "role": self.role,
            "model_tier": self.model_tier,
            "dispatched_model": self.dispatched_model,
            "owned_paths": list(self.owned_paths),
            "done_check": self.done_check,
            "domain_pack": self.domain_pack,
            "autonomy_tier": self.autonomy_tier,
            "security_sensitive": self.security_sensitive,
            "fix_round": self.fix_round,
        }


@dataclasses.dataclass(frozen=True)
class AgentReport:
    """DoIA v0.4.0 structured subagent completion report."""

    task_card_id: str
    role: str
    dispatched_model: str
    raw_text: str
    model_tier: str = "pro"
    domain_pack: str | None = None
    reviewed_implementer: bool = False
    findings: tuple[str, ...] = ()

    @property
    def reported_model(self) -> str | None:
        """Parsed ``MODEL:`` value from ``raw_text``, or ``None`` if absent."""
        return extract_reported_model(self.raw_text)

    def to_dict(self) -> dict[str, Any]:
        """Serialize report metadata to a JSON-compatible dictionary."""
        return {
            "task_card_id": self.task_card_id,
            "role": self.role,
            "model_tier": self.model_tier,
            "dispatched_model": self.dispatched_model,
            "reported_model": self.reported_model,
            "domain_pack": self.domain_pack,
            "reviewed_implementer": self.reviewed_implementer,
            "findings": list(self.findings),
        }


@dataclasses.dataclass(frozen=True)
class ValidationResult:
    """Deterministic validation result for a single brief or report."""

    schema_version: str
    target_kind: str
    verdict: str
    passed: bool
    codes: tuple[str, ...]
    errors: tuple[str, ...]
    details: dict[str, Any]
    digest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize validation result to a JSON-compatible dictionary."""
        return {
            "schema_version": self.schema_version,
            "target_kind": self.target_kind,
            "verdict": self.verdict,
            "passed": self.passed,
            "codes": list(self.codes),
            "errors": list(self.errors),
            "details": self.details,
            "digest_sha256": self.digest_sha256,
        }


@dataclasses.dataclass(frozen=True)
class CouncilDecision:
    """Deterministic adversarial council enforcement verdict."""

    schema_version: str
    doia_version: str
    verdict: str
    passed: bool
    tier: int
    security_sensitive: bool
    requires_adversarial: bool
    roles_present: tuple[str, ...]
    adversarial_reviewers: int
    model_mismatches: tuple[str, ...]
    codes: tuple[str, ...]
    reasons: tuple[str, ...]
    digest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize council decision to a JSON-compatible dictionary."""
        return {
            "schema_version": self.schema_version,
            "doia_version": self.doia_version,
            "verdict": self.verdict,
            "passed": self.passed,
            "tier": self.tier,
            "security_sensitive": self.security_sensitive,
            "requires_adversarial": self.requires_adversarial,
            "roles_present": list(self.roles_present),
            "adversarial_reviewers": self.adversarial_reviewers,
            "model_mismatches": list(self.model_mismatches),
            "codes": list(self.codes),
            "reasons": list(self.reasons),
            "digest_sha256": self.digest_sha256,
        }


def _check_owned_paths(owned_paths: Sequence[str], codes: list[str], errors: list[str]) -> None:
    """Validate brief owned paths are non-empty, relative, and traversal-free."""
    if not owned_paths:
        codes.append("MISSING_OWNED_PATHS")
        errors.append("Brief must declare at least one owned path.")
        return
    for raw_path in owned_paths:
        cleaned = raw_path.strip()
        if not cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
            codes.append("INVALID_OWNED_PATH")
            errors.append(f"Invalid owned path: {raw_path!r}.")
            return


def _check_brief_core_fields(brief: AgentBrief, codes: list[str], errors: list[str]) -> None:
    """Validate role, model tier, dispatched model, and optional domain pack."""
    if brief.role not in CANONICAL_PROCESS_ROLES:
        codes.append("INVALID_ROLE")
        errors.append(f"Unsupported process role: {brief.role!r}.")
    if brief.model_tier not in CANONICAL_MODEL_TIERS:
        codes.append("INVALID_MODEL_TIER")
        errors.append(f"Unsupported model tier: {brief.model_tier!r}.")
    model_clean = brief.dispatched_model.strip()
    if not model_clean or model_clean.lower() in _FORBIDDEN_MODEL_TOKENS:
        codes.append("INVALID_DISPATCHED_MODEL")
        errors.append("Brief must name an explicit dispatched_model (never inherit/auto).")
    if brief.domain_pack is not None and brief.domain_pack not in CANONICAL_DOMAIN_PACKS:
        codes.append("INVALID_DOMAIN_PACK")
        errors.append(f"Unsupported domain pack: {brief.domain_pack!r}.")


def _check_brief_governance(brief: AgentBrief, codes: list[str], errors: list[str]) -> None:
    """Validate task card ID, done check, autonomy tier, and fix-round cap."""
    if not _TASK_CARD_RE.match(brief.task_card_id.strip()):
        codes.append("MISSING_TASK_CARD_ID")
        errors.append(f"Invalid or missing SAFO task card ID: {brief.task_card_id!r}.")
    if not brief.done_check.strip():
        codes.append("MISSING_DONE_CHECK")
        errors.append("Brief must include a non-empty done_check command or criterion.")
    if brief.autonomy_tier not in VALID_AUTONOMY_TIERS:
        codes.append("INVALID_AUTONOMY_TIER")
        errors.append(f"Autonomy tier must be 0, 1, or 2; got {brief.autonomy_tier!r}.")
    if brief.fix_round < 1:
        codes.append("INVALID_FIX_ROUND")
        errors.append(f"fix_round must be >= 1; got {brief.fix_round!r}.")
    if brief.fix_round > MAX_FIX_ROUNDS:
        codes.append("FIX_ROUND_CAP_EXCEEDED")
        errors.append(f"DoIA 2-round fix cap exceeded (fix_round={brief.fix_round}); escalate.")


def validate_brief(brief: AgentBrief) -> ValidationResult:
    """Validate an ``AgentBrief`` against DoIA v0.4.0 contract rules."""
    codes: list[str] = []
    errors: list[str] = []
    _check_brief_core_fields(brief, codes, errors)
    _check_owned_paths(brief.owned_paths, codes, errors)
    _check_brief_governance(brief, codes, errors)

    if not codes:
        verdict = Verdict.PASS.value
    elif "FIX_ROUND_CAP_EXCEEDED" in codes:
        verdict = Verdict.BLOCKED.value
    else:
        verdict = Verdict.FAIL.value

    details = brief.to_dict()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target_kind": "brief",
        "verdict": verdict,
        "codes": codes,
        "details": details,
    }
    return ValidationResult(
        schema_version=SCHEMA_VERSION,
        target_kind="brief",
        verdict=verdict,
        passed=verdict == Verdict.PASS.value,
        codes=tuple(codes),
        errors=tuple(errors),
        details=details,
        digest_sha256=_canonical_sha256(payload),
    )


def _check_report_against_brief(
    report: AgentReport,
    brief: AgentBrief | None,
    codes: list[str],
    errors: list[str],
) -> str:
    """Validate report alignment with an optional originating brief and return expected model."""
    if brief is None:
        return report.dispatched_model.strip()
    if report.role != brief.role:
        codes.append("ROLE_MISMATCH")
        errors.append(f"Report role {report.role!r} does not match brief role {brief.role!r}.")
    if report.task_card_id != brief.task_card_id:
        codes.append("TASK_CARD_MISMATCH")
        errors.append(
            f"Report task_card_id {report.task_card_id!r} != brief {brief.task_card_id!r}."
        )
    return brief.dispatched_model.strip()


def validate_report(report: AgentReport, brief: AgentBrief | None = None) -> ValidationResult:
    """Validate an ``AgentReport``, enforcing explicit ``MODEL:`` line parity."""
    codes: list[str] = []
    errors: list[str] = []

    if report.role not in CANONICAL_PROCESS_ROLES:
        codes.append("INVALID_ROLE")
        errors.append(f"Unsupported process role: {report.role!r}.")
    if report.model_tier not in CANONICAL_MODEL_TIERS:
        codes.append("INVALID_MODEL_TIER")
        errors.append(f"Unsupported model tier: {report.model_tier!r}.")
    if report.domain_pack is not None and report.domain_pack not in CANONICAL_DOMAIN_PACKS:
        codes.append("INVALID_DOMAIN_PACK")
        errors.append(f"Unsupported domain pack: {report.domain_pack!r}.")

    expected_model = _check_report_against_brief(report, brief, codes, errors)
    reported_model = extract_reported_model(report.raw_text)
    if reported_model is None:
        codes.append("MISSING_MODEL_LINE")
        errors.append("Report must include an explicit 'MODEL: <model_id>' line.")
    elif not expected_model:
        codes.append("INVALID_DISPATCHED_MODEL")
        errors.append("Expected dispatched_model cannot be empty.")
    elif reported_model != expected_model:
        codes.append("MODEL_MISMATCH")
        errors.append(
            f"MODEL_MISMATCH: dispatched {expected_model!r} but report declared {reported_model!r}."
        )

    verdict = Verdict.PASS.value if not codes else Verdict.FAIL.value
    details = report.to_dict()
    details["expected_model"] = expected_model
    payload = {
        "schema_version": SCHEMA_VERSION,
        "target_kind": "report",
        "verdict": verdict,
        "codes": codes,
        "details": details,
    }
    return ValidationResult(
        schema_version=SCHEMA_VERSION,
        target_kind="report",
        verdict=verdict,
        passed=verdict == Verdict.PASS.value,
        codes=tuple(codes),
        errors=tuple(errors),
        details=details,
        digest_sha256=_canonical_sha256(payload),
    )


def _audit_council_reports(
    reports: Sequence[AgentReport],
) -> tuple[list[str], list[str], list[str], int, bool]:
    """Validate all reports and collect mismatches, adversarial count, and security flag."""
    codes: list[str] = []
    reasons: list[str] = []
    mismatches: list[str] = []
    adversarial_challenges = 0
    has_security_pack = False

    for report in reports:
        result = validate_report(report)
        if report.domain_pack == "fw-t3-security":
            has_security_pack = True
        if not result.passed:
            for code in result.codes:
                if code not in codes:
                    codes.append(code)
            reasons.extend(result.errors)
            if "MODEL_MISMATCH" in result.codes:
                mismatches.append(
                    f"{report.role}: expected={report.dispatched_model}, got={report.reported_model}"
                )
        elif report.role == "adversarial_reviewer" and _report_challenges_implementer(report):
            adversarial_challenges += 1

    return codes, reasons, mismatches, adversarial_challenges, has_security_pack


def enforce_adversarial_council(
    tier: int,
    reports: Sequence[AgentReport],
    *,
    security_sensitive: bool = False,
) -> CouncilDecision:
    """Enforce DoIA v0.4.0 adversarial council requirements for a task tier.

    Requires at least one valid ``adversarial_reviewer`` report that explicitly
    challenged/reviewed the ``implementer`` output whenever ``tier >= 1`` or
    the change is ``security_sensitive`` (including ``fw-t3-security`` pack).
    Returns ``PASS`` or ``BLOCKED``.
    """
    codes: list[str] = []
    reasons: list[str] = []
    roles_present = tuple(sorted({report.role for report in reports}))

    if tier not in VALID_AUTONOMY_TIERS:
        codes.append("INVALID_AUTONOMY_TIER")
        reasons.append(f"Autonomy tier must be 0, 1, or 2; got {tier!r}.")
    if not reports:
        codes.append("EMPTY_REPORTS")
        reasons.append("At least one agent report is required.")

    rep_codes, rep_reasons, mismatches, adv_challenges, has_sec_pack = _audit_council_reports(
        reports
    )
    codes.extend(c for c in rep_codes if c not in codes)
    reasons.extend(rep_reasons)

    effective_security = security_sensitive or has_sec_pack
    requires_adversarial = (tier >= 1) or effective_security
    adv_reports = [r for r in reports if r.role == "adversarial_reviewer"]

    if requires_adversarial and not adv_reports:
        codes.append("ADVERSARIAL_REVIEWER_REQUIRED")
        reasons.append(
            "Tier >= 1 or security-sensitive changes require an adversarial_reviewer report."
        )
    elif requires_adversarial and adv_challenges == 0:
        codes.append("ADVERSARIAL_CHALLENGE_MISSING")
        reasons.append(
            "adversarial_reviewer report must explicitly challenge or review implementer output."
        )

    verdict = Verdict.PASS.value if not codes else Verdict.BLOCKED.value
    payload = {
        "schema_version": SCHEMA_VERSION,
        "doia_version": DOIA_VERSION,
        "verdict": verdict,
        "tier": tier,
        "security_sensitive": effective_security,
        "requires_adversarial": requires_adversarial,
        "roles_present": list(roles_present),
        "adversarial_reviewers": len(adv_reports),
        "model_mismatches": mismatches,
        "codes": codes,
    }
    return CouncilDecision(
        schema_version=SCHEMA_VERSION,
        doia_version=DOIA_VERSION,
        verdict=verdict,
        passed=verdict == Verdict.PASS.value,
        tier=tier,
        security_sensitive=effective_security,
        requires_adversarial=requires_adversarial,
        roles_present=roles_present,
        adversarial_reviewers=len(adv_reports),
        model_mismatches=tuple(mismatches),
        codes=tuple(codes),
        reasons=tuple(reasons),
        digest_sha256=_canonical_sha256(payload),
    )


def run_demo() -> dict[str, Any]:
    """Run deterministic DoIA v0.4.0 brief, report, and council validation scenarios."""
    valid_brief = AgentBrief(
        task_card_id="#W22-01",
        role="implementer",
        model_tier="pro",
        dispatched_model="gemini-2.5-pro",
        owned_paths=("doia_brief_validator.py", "test_doia_brief_validator.py"),
        done_check="python3 -m unittest test_doia_brief_validator.py -q",
        domain_pack="swarm-infra",
        autonomy_tier=1,
    )
    invalid_brief = AgentBrief(
        task_card_id="#W22-01",
        role="rogue_agent",
        model_tier="ultra-cloud",
        dispatched_model="inherit",
        owned_paths=(),
        done_check="",
        domain_pack="unknown-pack",
    )
    impl_report = AgentReport(
        task_card_id="#W22-01",
        role="implementer",
        model_tier="pro",
        dispatched_model="gemini-2.5-pro",
        domain_pack="swarm-infra",
        raw_text="ROLE: implementer\nMODEL: gemini-2.5-pro\nGATE: unittest exit=0\n",
    )
    adv_report = AgentReport(
        task_card_id="#W22-01",
        role="adversarial_reviewer",
        model_tier="pro",
        dispatched_model="gemini-2.5-pro",
        domain_pack="fw-t3-security",
        reviewed_implementer=True,
        findings=("Verified MODEL_MISMATCH blocks council approval.",),
        raw_text=(
            "ROLE: adversarial_reviewer\n"
            "MODEL: gemini-2.5-pro\n"
            "REVIEW_TARGET: implementer\n"
            "CHALLENGE: Checked boundary cases on Tier 0 security-sensitive override.\n"
        ),
    )
    mismatch_report = AgentReport(
        task_card_id="#W22-01",
        role="reviewer",
        model_tier="flash",
        dispatched_model="gemini-2.5-flash",
        raw_text="ROLE: reviewer\nMODEL: gemini-2.5-pro\n",
    )

    scenarios = {
        "valid_brief": validate_brief(valid_brief).to_dict(),
        "invalid_brief": validate_brief(invalid_brief).to_dict(),
        "model_mismatch_report": validate_report(mismatch_report).to_dict(),
        "tier0_single_agent": enforce_adversarial_council(0, [impl_report]).to_dict(),
        "tier1_missing_adversarial": enforce_adversarial_council(1, [impl_report]).to_dict(),
        "tier1_with_adversarial": enforce_adversarial_council(
            1, [impl_report, adv_report]
        ).to_dict(),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "doia_version": DOIA_VERSION,
        "canonical_process_roles": sorted(CANONICAL_PROCESS_ROLES),
        "canonical_domain_packs": sorted(CANONICAL_DOMAIN_PACKS),
        "canonical_model_tiers": sorted(CANONICAL_MODEL_TIERS),
        "scenarios": scenarios,
        "demo_sha256": _canonical_sha256(scenarios),
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    """Create the deterministic CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="DoIA v0.4.0 Brief & Adversarial Council Validator (#W22-01)."
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run deterministic DoIA v0.4.0 brief and adversarial council demo.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint supporting ``--demo`` and ``--json``."""
    args = _build_arg_parser().parse_args(argv)
    report = run_demo()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    print(f"DoIA Brief & Adversarial Council Validator v{DOIA_VERSION}")
    for name, item in report["scenarios"].items():
        print(f"  - {name}: {item['verdict']} (codes={item['codes']})")
    print(f"demo_sha256={report['demo_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
