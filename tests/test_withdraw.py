import json
from pathlib import Path

import pytest

from attest.__main__ import main
from attest.ledger import Claim, LedgerError, append_records, read_records

SYNTHETIC = Path(__file__).resolve().parent / "fixtures" / "synthetic"


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "log.jsonl"
    assert main(["import-audit", "--dir", str(SYNTHETIC), "--out", str(path)]) == 0
    return path


def withdraw(log, id="rain-total", reason="Split | in two."):
    return main(["withdraw", "--ledger", str(log), "--id", id, "--reason", reason])


def test_withdrawn_claim_leaves_the_results_but_stays_visible(log, tmp_path):
    before, out = log.read_text(), tmp_path / "out"
    assert withdraw(log) == 0
    assert main(["impact", "--ledger", str(log), "--all", "--out", str(out)]) == 0
    data = json.loads((out / "IMPACT.json").read_text())
    assert "rain-total" not in data["overall"] and len(data["overall"]) == 6
    assert "rain-total" not in {r["claim_id"] for r in data["results"]}
    assert data["withdrawn"] == {"rain-total": "Split | in two."}
    assert not (out / "errata" / "rain-total.md").exists()
    report = (out / "IMPACT.md").read_text()
    assert "## Withdrawn claims" in report and "| rain-total | Split \\| in two. |" in report
    assert log.read_text().startswith(before)
    assert ("Claim", "rain-total") in read_records(str(log))[0]


def test_report_without_withdrawals_does_not_mention_them(log, tmp_path):
    assert main(["impact", "--ledger", str(log), "--all", "--out", str(tmp_path / "out")]) == 0
    assert "Withdrawn" not in (tmp_path / "out" / "IMPACT.md").read_text()


def test_withdrawal_is_final(log, capsys):
    assert withdraw(log) == 0
    after = log.read_text()
    assert withdraw(log) == 0  # same again: nothing added
    assert main(["import-audit", "--dir", str(SYNTHETIC), "--out", str(log)]) == 0  # does not bring it back
    assert withdraw(log, reason="Another reason") == 2
    with pytest.raises(LedgerError, match="use a new id"):
        append_records(str(log), [Claim("rain-total", "r", "new text", recorded_at="now")])
    assert main(["commit", "--ledger", str(log), "--id", "rain-total", "--record", "r", "--text", "t",
                 "--no-code", "x", "--replace"]) == 2
    assert log.read_text() == after


def test_bad_withdrawals_are_refused(log, tmp_path):
    before = log.read_text()
    assert withdraw(log, id="no-such-claim") == 2
    assert withdraw(log, reason="  ") == 2
    assert log.read_text() == before
    assert withdraw(tmp_path / "missing.jsonl") == 2 and not (tmp_path / "missing.jsonl").exists()
