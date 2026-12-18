import json
import shutil
from pathlib import Path

import pytest

from attest.__main__ import main
from attest.audit_import import load_audit
from attest.checks.impact import IMPACT_CLASSES, check_impact
from attest.ledger import Claim, Defect, LedgerError, _entry_hash, append_records, read_records

SYNTHETIC = Path(__file__).resolve().parent / "fixtures" / "synthetic"
A, B = "a" * 64, "b" * 64

EXPECTED = {  # claim: classes for S1, S2, S3
    "rain-total": ("EXPOSED_ACTIVE", "EXPOSED_REVIEW", "NOT_EXPOSED"),
    "rain-peak": ("EXPOSED_INACTIVE", "EXPOSED_INACTIVE", "EXPOSED_REVIEW"),
    "wind-mean": ("NOT_EXPOSED", "EXPOSED_INACTIVE", "NOT_EXPOSED"),
    "wind-gust": ("UNDETERMINED", "NOT_EXPOSED", "NOT_EXPOSED"),
    "snow-depth": ("UNTRACEABLE",) * 3,
    "sun-hours": ("NOT_EXPOSED",) * 3,  # states that no code was used
    "fog-hours": ("EXPOSED_REVIEW", "EXPOSED_REVIEW", "NOT_EXPOSED"),
}


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "records.jsonl"
    assert main(["import-audit", "--dir", str(SYNTHETIC), "--out", str(path)]) == 0
    return path


def classify(versions, statuses, config, known=(A, B), rule="level > 0"):
    return check_impact(Claim("c", "r", "t", versions, config), Defect("X", "t", "e", statuses, rule), set(known))


def test_every_class_on_the_synthetic_audit(ledger, tmp_path):
    out = tmp_path / "out"
    assert main(["impact", "--ledger", str(ledger), "--all", "--out", str(out)]) == 0
    data = json.loads((out / "IMPACT.json").read_text())
    got = {}
    for r in data["results"]:
        got.setdefault(r["claim_id"], []).append(r["verdict"])
    assert {k: tuple(v) for k, v in got.items()} == EXPECTED
    assert {v for row in EXPECTED.values() for v in row} == set(IMPACT_CLASSES)
    assert all(r["cited_field"] for r in data["results"] if r["verdict"] in ("EXPOSED_ACTIVE", "EXPOSED_INACTIVE"))
    assert "21 mm \\| 0.8 in" in (out / "IMPACT.md").read_text()
    assert "21 mm | 0.8 in" in (out / "errata" / "rain-peak.md").read_text()


def test_errata_only_for_exposed_claims(ledger, tmp_path):
    out = tmp_path / "out"
    assert main(["impact", "--ledger", str(ledger), "--defect", "S1", "--out", str(out)]) == 0
    assert {p.stem for p in (out / "errata").iterdir()} == {"rain-total", "fog-hours"}
    text = (out / "errata" / "rain-total.md").read_text()
    assert text.startswith("The software behind this result had a known fault that was active")
    for part in ("Yearly rain is 812 mm.", "Smoothed totals are too high.", "run_config.smoothing = 5",
                 "Recommendation only: compare with the published record before use."):
        assert part in text
    review = (out / "errata" / "fog-hours.md").read_text()
    assert "do not show whether it affected this result" in review.splitlines()[0]


@pytest.mark.parametrize("versions, statuses, config, expected", [
    ([B], {A: "PRESENT"}, {"level": 0}, "UNDETERMINED"),             # known version nobody assessed
    ([A, "c" * 64], {A: "FIXED"}, {}, "UNDETERMINED"),               # one version is unknown
    ([A, "c" * 64], {A: "PRESENT"}, {"level": 0}, "UNDETERMINED"),   # inactive, but one version unknown
    ([A, "c" * 64], {A: "PRESENT"}, {"level": 1}, "EXPOSED_ACTIVE"),
    (["c" * 64], {}, {"level": 0}, "UNTRACEABLE"),
    ([A], {A: "PRESENT"}, {"level": "0"}, "EXPOSED_REVIEW"),         # text is not a number
    ([A], {A: "PRESENT"}, {"level": False}, "EXPOSED_REVIEW"),
    ([A], {A: "PRESENT"}, {"level": float("nan")}, "EXPOSED_REVIEW"),
    ([A], {A: "PRESENT"}, {"level": None}, "EXPOSED_REVIEW"),
    ([A, B], {A: "FIXED", B: "CHANGED"}, {}, "EXPOSED_REVIEW"),
])
def test_missing_evidence_never_clears_a_claim(versions, statuses, config, expected):
    assert classify(versions, statuses, config).verdict == expected


@pytest.mark.parametrize("active, possible, config, expected", [
    ("", 'kind in ["x", "y"]', {"kind": "z"}, "EXPOSED_INACTIVE"),
    ("", 'kind in ["x", "y"]', {"kind": "x"}, "EXPOSED_REVIEW"),  # possible is not proof
    ("", 'kind in ["x", "y"]', {}, "EXPOSED_REVIEW"),
    ("", 'kind in ["x", "y"]', {"kind": ["z"]}, "EXPOSED_REVIEW"),
    ('kind == "x"', 'kind != "z"', {"kind": "x"}, "EXPOSED_ACTIVE"),
    ('kind == "x"', 'kind != "z"', {"kind": "new"}, "EXPOSED_REVIEW"),  # neither rule settles it
    ('kind == "x"', 'kind != "z"', {"kind": "z"}, "EXPOSED_INACTIVE"),
    ('kind == "x"', "size > 1", {"kind": "new"}, "EXPOSED_REVIEW"),  # only possible_when can clear
    ('kind == "x"', "size > 1", {"kind": "x", "size": 0}, "EXPOSED_ACTIVE"),  # rules disagree
])
def test_possible_when_can_clear_but_not_confirm(active, possible, config, expected):
    defect = Defect("X", "t", "e", {A: "PRESENT"}, active, possible)
    result = check_impact(Claim("c", "r", "t", [A], config), defect, {A})
    assert result.verdict == expected
    assert bool(result.cited_field) == (expected in ("EXPOSED_ACTIVE", "EXPOSED_INACTIVE"))


def test_record_log_is_append_only_and_detects_edits(ledger):
    before = ledger.read_text()
    records, _ = load_audit(str(SYNTHETIC))
    assert append_records(str(ledger), records) == 0  # nothing new
    assert append_records(str(ledger), [Claim("snow-depth", "r", "corrected")]) == 1
    assert ledger.read_text().startswith(before)
    current, head, length = read_records(str(ledger))
    assert current[("Claim", "snow-depth")].text == "corrected" and length == len(records) + 1

    lines = ledger.read_text().splitlines(keepends=True)
    forged = json.loads(lines[0])
    forged["data"]["label"] = "v9"
    forged["hash"] = _entry_hash(forged)
    for bad in (
        [json.dumps(forged) + "\n"] + lines[1:],    # edited, with its own hash recomputed
        [lines[0].replace("v1", "v9")] + lines[1:],  # edited
        [lines[1], lines[0]] + lines[2:],            # reordered
        lines[:3] + lines[4:],                       # line removed
    ):
        ledger.write_text("".join(bad))
        with pytest.raises(LedgerError):
            read_records(str(ledger))


@pytest.mark.parametrize("make", [
    lambda: Claim("../escape", "r", "t"),
    lambda: Claim("c", "r", "t", ["abc123"]),
    lambda: Claim("c", "r", "t", [A], {}, "no code was used"),  # contradicts itself
    lambda: Claim("c", "r", "t", [], {}, True),                 # gives no reason
    lambda: Defect("X", "t", "e", {A: "MAYBE"}),
    lambda: Defect("X", "t", "e", {}, "mode != off"),
    lambda: Defect("X", "t", "e", {}, 'mode > "off"'),
    lambda: Defect("X", "t", "e", {}, "__import__('os')"),
    lambda: Defect("X", "t", "e", {}, "", "kind in []"),
    lambda: Defect("X", "t", "e", {}, "", "margin [1]"),
])
def test_malformed_records_are_refused(make):
    with pytest.raises(LedgerError):
        make()


def test_cli_refuses_bad_requests(ledger, tmp_path, capsys):
    out = tmp_path / "out"
    assert main(["impact", "--ledger", str(ledger), "--defect", "S9", "--out", str(out)]) == 2
    assert "S9" in capsys.readouterr().err and not out.exists()
    out.mkdir()
    (out / "old.md").write_text("old draft")
    assert main(["impact", "--ledger", str(ledger), "--all", "--out", str(out)]) == 2
    assert [p.name for p in out.iterdir()] == ["old.md"]


def test_import_ignores_locations_lines_and_audit_conclusions(tmp_path):
    folder = tmp_path / "audit"
    shutil.copytree(SYNTHETIC, folder)
    (folder / "expected_classes.csv").write_text("id,audit_class\nrain-total,SECRET-ANSWER\n")
    records, skipped = load_audit(str(folder))
    assert skipped == 1 and len(records) == 4 + 3 + 7
    for word in ("ignored-location", "ignored-lines", "SECRET-ANSWER"):
        assert word not in repr(records)
