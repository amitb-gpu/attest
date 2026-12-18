"""Impact pack: which claims rest on code that has a known defect?

Rules only, no model. Missing evidence never clears a claim: an exposed claim
with no run_config evidence is EXPOSED_REVIEW.
"""
from __future__ import annotations

import math
import operator
from dataclasses import dataclass

from ..ledger import CheckResult, is_number, parse_rule

CODE_VERSION = "attest-impact-0.1.0"

# Most serious first. The overall class of a claim is the first one it has.
IMPACT_CLASSES = (
    "EXPOSED_ACTIVE", "EXPOSED_REVIEW", "UNTRACEABLE",
    "UNDETERMINED", "EXPOSED_INACTIVE", "NOT_EXPOSED",
)
NEEDS_ERRATUM = ("EXPOSED_ACTIVE", "EXPOSED_REVIEW")

_OPS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt,
        "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "in": lambda value, names: value in names}


@dataclass(frozen=True)
class ImpactResult(CheckResult):
    """A CheckResult whose verdict is an impact class."""
    claim_id: str = ""
    defect_id: str = ""
    cited_field: str = ""


def evaluate_rule(rule: str, run_config: dict):
    """Return (True, False or None for unknown, evidence, field cited)."""
    if not rule:
        return None, "the defect has no rule", ""
    name, op, literal = parse_rule(rule)
    value = run_config.get(name)
    if value is None:
        return None, f"run_config does not record {name}", ""
    sample = literal[0] if op == "in" else literal
    same_type = (is_number(value) and is_number(sample)) or type(value) is type(sample)
    if not same_type or (is_number(value) and not math.isfinite(value)):
        return None, f"run_config.{name} = {value!r} cannot be compared with `{rule}`", ""
    active = _OPS[op](value, literal)
    shown = f"{name} in [{len(literal)} names]" if op == "in" and len(literal) > 3 else rule
    return active, f"run_config.{name} = {value!r}, so `{shown}` is {str(active).lower()}", name


def _describe(statuses: dict) -> str:
    """Group versions by status, showing at most three short hashes each."""
    groups = {}
    for sha, status in statuses.items():
        groups.setdefault(status, []).append(sha[:12])
    parts = []
    for status, shas in groups.items():
        more = f" and {len(shas) - 3} more" if len(shas) > 3 else ""
        parts.append(f"{status} in {', '.join(shas[:3])}{more}")
    return "; ".join(parts)


def check_impact(claim, defect, known_versions) -> ImpactResult:
    def result(verdict, evidence, cited=""):
        return ImpactResult(
            name="impact", verdict=verdict, evidence=evidence, artifact=claim.record,
            code_version=CODE_VERSION, claim_id=claim.id, defect_id=defect.id, cited_field=cited,
        )

    if claim.no_code:
        return result("NOT_EXPOSED", f"the claim states that it used none of this code: {claim.no_code}")
    if not claim.code_versions:
        return result("UNTRACEABLE", "the claim has no code version")
    if not any(sha in known_versions for sha in claim.code_versions):
        return result("UNTRACEABLE", "none of the claim's code versions is known")

    # A version that is unknown, or that nobody assessed, is an open question.
    statuses = {
        sha: defect.status_by_version.get(sha, "UNDETERMINED") if sha in known_versions else "UNDETERMINED"
        for sha in claim.code_versions
    }
    found = _describe(statuses)
    unsettled = "UNDETERMINED" in statuses.values()
    if not {"PRESENT", "CHANGED"} & set(statuses.values()):
        return result("UNDETERMINED" if unsettled else "NOT_EXPOSED", found)

    active, why, cited = evaluate_rule(defect.active_when, claim.run_config)
    if active:
        return result("EXPOSED_ACTIVE", f"{found}; {why}", cited)
    if defect.possible_when:
        active, why, cited = evaluate_rule(defect.possible_when, claim.run_config)
        if active:
            return result("EXPOSED_REVIEW", f"{found}; {why}, so the defect may have been active")
    if active is None:
        return result("EXPOSED_REVIEW", f"{found}; {why}")
    return result("UNDETERMINED" if unsettled else "EXPOSED_INACTIVE", f"{found}; {why}", cited)


def run_impact_checks(claims, defects, known_versions):
    return [check_impact(c, d, known_versions) for c in claims for d in defects]


def overall_class(results) -> str:
    return min((r.verdict for r in results), key=IMPACT_CLASSES.index)
