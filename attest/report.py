"""Report generator: ledger -> markdown, no model calls."""
from __future__ import annotations

from .checks.impact import IMPACT_CLASSES, NEEDS_ERRATUM, overall_class


def render_markdown(ledger) -> str:
    lines = [
        f"# Attest report — {ledger.run_id}",
        "",
        f"**Headline: {ledger.headline}**",
        "",
        "## Checks",
        "",
        "| Check | Verdict | Evidence |",
        "|---|---|---|",
    ]
    for c in ledger.checks:
        lines.append(f"| {c.name} | {c.verdict} | {c.evidence} |")
    lines += ["", "## Notes", ""]
    for n in ledger.notes:
        lines.append(f"- {n}")
    lines.append("")
    return "\n".join(lines)


def _line(text) -> str:
    return " ".join(str(text).split())


def _cell(text) -> str:
    return _line(text).replace("|", "\\|")


def render_impact_markdown(claims, defects, results_by_claim, ledger_head: str, withdrawn=()) -> str:
    """results_by_claim: {claim id: [ImpactResult, one per defect]}"""
    overall = {c.id: overall_class(results_by_claim[c.id]) for c in claims}
    count = {k: list(overall.values()).count(k) for k in IMPACT_CLASSES}
    to_check = sum(count[k] for k in NEEDS_ERRATUM)
    lines = [
        "# Impact report",
        "",
        f"**{to_check} of {len(claims)} claims rest on code with a defect listed here and need a check; "
        f"for {count['EXPOSED_ACTIVE']} of them the run settings show a defect was active.**",
        "",
        f"Defects: {', '.join(d.id for d in defects)}. Record log head: `{ledger_head}`.",
        "",
        "Classes come from fixed rules. EXPOSED_REVIEW means the records do not show "
        "whether the defect affected the run; it is not a finding that it did.",
        "",
        "## Claims",
        "",
        "| Claim | Text | Record | Overall | Active | Review |",
        "|---|---|---|---|---|---|",
    ]
    for c in claims:
        ids = {k: ", ".join(r.defect_id for r in results_by_claim[c.id] if r.verdict == k) for k in NEEDS_ERRATUM}
        lines.append(f"| {_cell(c.id)} | {_cell(c.text)} | {_cell(c.record)} | {overall[c.id]} | "
                     f"{ids['EXPOSED_ACTIVE'] or '-'} | {ids['EXPOSED_REVIEW'] or '-'} |")
    if withdrawn:
        lines += ["", "## Withdrawn claims", "", "Not counted or classified above. The log keeps their records.", "",
                  "| Claim | Reason | Withdrawn |", "|---|---|---|"]
        lines += [f"| {_cell(w.id)} | {_cell(w.reason)} | {w.recorded_at or '-'} |" for w in withdrawn]
    lines += ["", "## Every claim and defect", "", "| Claim | Record | Defect | Class | Evidence |", "|---|---|---|---|---|"]
    for c in claims:
        for r in results_by_claim[c.id]:
            lines.append(f"| {_cell(c.id)} | {_cell(c.record)} | {r.defect_id} | {r.verdict} | {_cell(r.evidence)} |")
    return "\n".join(lines) + "\n"


def render_erratum(claim, defects_by_id, results) -> str:
    """Draft notice for one claim. `results` holds only its exposed classes."""
    ordered = sorted(results, key=lambda r: IMPACT_CLASSES.index(r.verdict))
    if ordered[0].verdict == "EXPOSED_ACTIVE":
        opening = "The software behind this result had a known fault that was active in this run, so the result may need correcting."
    else:
        opening = "The software behind this result had a known fault, and the records do not show whether it affected this result."
    lines = [
        opening, "",
        f"# Draft notice: {_line(claim.id)}", "",
        f"**Record:** {_line(claim.record)}", "",
        f"**Claim:** {_line(claim.text)}", "",
        "## Defects", "",
    ]
    for r in ordered:
        d = defects_by_id[r.defect_id]
        lines += [f"- **{d.id}, {_line(d.title)}** ({r.verdict})",
                  f"  - Effect: {_line(d.effect)}",
                  f"  - Evidence: {_line(r.evidence)}"]
    lines += ["", "## Code versions", ""]
    lines += [f"- `{sha}`" for sha in claim.code_versions]
    if claim.artifacts:
        lines += ["", "## Result files", ""]
        lines += [f"- {_line(name)}: `{sha}`" for name, sha in claim.artifacts.items()]
    if claim.recorded_at:
        lines += ["", f"Code, settings and result files were recorded with `attest commit` at {claim.recorded_at}."]
    lines += ["", "Recommendation only: compare with the published record before use.", ""]
    return "\n".join(lines)
