"""Compare `attest impact --all` with an audit done by hand.

The audit is not public, so it lives in the untracked local_fixtures/ folder and
these tests skip without it. expected_classes.csv holds the audit's own class for
each claim; the importer never reads it. Its known_disagreement column gives the
reason for a mismatch already reported. Such a claim shows as XFAIL, not as a pass.
"""
import csv
import json
from pathlib import Path

import pytest

from attest.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
AUDITS = sorted(ROOT.glob("local_fixtures/*/expected_classes.csv"))
ALLOWED = {
    "AFFECTED": {"EXPOSED_ACTIVE", "EXPOSED_REVIEW"},
    "POSSIBLY_AFFECTED": {"EXPOSED_ACTIVE", "EXPOSED_REVIEW"},
    "UNAFFECTED": {"NOT_EXPOSED", "EXPOSED_INACTIVE", "EXPOSED_REVIEW"},
    "UNTRACEABLE": {"UNTRACEABLE"},
}

pytestmark = pytest.mark.skipif(not AUDITS, reason="no local audit fixture")


@pytest.fixture(scope="module", params=AUDITS, ids=lambda p: p.parent.name)
def audit(request, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("acceptance")
    assert main(["import-audit", "--dir", str(request.param.parent), "--out", str(tmp / "r.jsonl")]) == 0
    assert main(["impact", "--ledger", str(tmp / "r.jsonl"), "--all", "--out", str(tmp / "out")]) == 0
    with open(request.param, newline="", encoding="utf-8") as fh:
        expected = {r["id"]: r for r in csv.DictReader(fh)}
    data = json.loads((tmp / "out" / "IMPACT.json").read_text())
    assert set(expected) == set(data["overall"])
    return expected, data


@pytest.mark.parametrize("audit_class", ALLOWED)
def test_agrees_with_the_audit(audit, audit_class):
    expected, data = audit
    rows = {i: r for i, r in expected.items() if r["audit_class"] == audit_class}
    assert rows
    wrong = {i: data["overall"][i] for i in rows if data["overall"][i] not in ALLOWED[audit_class]}
    known = {i for i, r in rows.items() if r["known_disagreement"]}
    assert set(wrong) == known, f"unexplained, or no longer wrong: {set(wrong) ^ known}"
    if audit_class in ("AFFECTED", "POSSIBLY_AFFECTED"):
        assert not wrong, "a miss can never be excused"
    if wrong:
        pytest.xfail(f"{len(wrong)} of {len(rows)} reported disagreements: {wrong}")


def test_inactive_always_cites_a_setting(audit):
    _, data = audit
    assert all(r["cited_field"] for r in data["results"] if r["verdict"] == "EXPOSED_INACTIVE")
