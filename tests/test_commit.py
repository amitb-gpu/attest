import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from attest.__main__ import main
from attest.ledger import LedgerError, read_records, sha256_file
from attest.commit import parse_settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def run(tmp_path):
    """A finished run: code, then settings, then a result."""
    for i, (name, text) in enumerate({
        "model.py": "print('rain')\n",
        "run.json": '{"smoothing": 5, "solver": {"mode": "fast", "steps": [1, 2]}}',
        "result.json": '{"rain": 812}',
    }.items()):
        (tmp_path / name).write_text(text)
        os.utime(tmp_path / name, (1000 + i, 1000 + i))
    return tmp_path


def commit(run, *extra, id="rain", text="Yearly rain is 812 mm.", code="model.py"):
    code_args = ["--code", str(run / code)] if code else []
    return main(["commit", "--ledger", str(run / "log.jsonl"), "--id", id, "--record", "Report", "--text", text,
                 *code_args, *extra])


def claim(run, id="rain"):
    return read_records(str(run / "log.jsonl"))[0][("Claim", id)]


def test_commit_records_code_settings_and_results(run):
    assert commit(run, "--config", str(run / "run.json"), "--artifact", str(run / "result.json"),
                  "--set", "seed=3", "--set", "grid=coarse") == 0
    c = claim(run)
    assert c.code_versions == [sha256_file(str(run / "model.py"))]
    assert c.run_config == {"smoothing": 5, "solver.mode": "fast", "solver.steps": [1, 2], "seed": 3, "grid": "coarse"}
    assert c.artifacts == {"result.json": sha256_file(str(run / "result.json"))}
    assert c.recorded_at.endswith("Z")
    assert str(run) not in (run / "log.jsonl").read_text()


def test_committed_claim_is_settled_by_a_later_audit(run):
    """The point of commit: an audit with no claims.csv finds the claim and its settings."""
    assert commit(run, "--config", str(run / "run.json"), "--artifact", str(run / "result.json")) == 0
    sha, audit = claim(run).code_versions[0], run / "audit"
    audit.mkdir()
    (audit / "ENGINE_INVENTORY.csv").write_text(f"sha256,version,earliest_mtime\n{sha},v1,\n")
    (audit / "DEFECT_MATRIX.csv").write_text(f"sha256,defect,status\n{sha},S1,PRESENT\n{sha},S2,PRESENT\n{sha},S3,PRESENT\n")
    (audit / "defects.csv").write_text(
        'id,title,effect,active_when\nS1,a,b,smoothing > 0\nS2,a,b,"solver.mode != ""fast"""\nS3,a,b,\n')
    log = str(run / "log.jsonl")
    assert main(["impact", "--ledger", log, "--all", "--out", str(run / "early")]) == 2  # no defects yet
    assert main(["import-audit", "--dir", str(audit), "--out", log]) == 0
    assert main(["impact", "--ledger", log, "--all", "--out", str(run / "out")]) == 0
    results = json.loads((run / "out" / "IMPACT.json").read_text())["results"]
    assert [r["verdict"] for r in results] == ["EXPOSED_ACTIVE", "EXPOSED_INACTIVE", "EXPOSED_REVIEW"]
    draft = (run / "out" / "errata" / "rain.md").read_text()
    assert "recorded with `attest commit`" in draft and claim(run).artifacts["result.json"] in draft


def test_a_committed_claim_cannot_be_changed_quietly(run, capsys):
    assert commit(run, "--set", "smoothing=5") == 0
    before = (run / "log.jsonl").read_text()
    assert commit(run, "--set", "smoothing=5") == 0  # same again: nothing added
    assert commit(run, "--set", "smoothing=0") == 2
    assert "already recorded" in capsys.readouterr().err
    (run / "ENGINE_INVENTORY.csv").write_text("sha256,version,earliest_mtime\n")
    (run / "DEFECT_MATRIX.csv").write_text("sha256,defect,status\n")
    (run / "claims.csv").write_text("id,record,claim,code_versions,run_config\nrain,Report,Other,,\n")
    assert main(["import-audit", "--dir", str(run), "--out", str(run / "log.jsonl")]) == 2
    assert (run / "log.jsonl").read_text() == before
    assert commit(run, "--set", "smoothing=0", "--replace") == 0
    assert claim(run).run_config == {"smoothing": 0}
    assert (run / "log.jsonl").read_text().startswith(before)


def test_code_changed_after_the_result_is_refused(run, capsys):
    os.utime(run / "model.py", (2000, 2000))
    result = ("--artifact", str(run / "result.json"))
    assert commit(run, *result) == 2
    assert "changed after result.json" in capsys.readouterr().err
    assert commit(run, *result, "--code-sha", "a" * 64, code=None) == 0
    assert claim(run).code_versions == ["a" * 64]


@pytest.mark.parametrize("name", ["api_key", "apiKey", "db.password", "auth_token", "aws.secret.value"])
def test_secrets_are_refused_without_printing_them(run, capsys, name):
    assert commit(run, "--set", f"{name}=hunter2") == 2
    out = capsys.readouterr()
    assert name in out.err and "hunter2" not in out.err + out.out
    assert not (run / "log.jsonl").exists()


def test_skip_leaves_a_setting_out(run):
    (run / "run.json").write_text('{"max_tokens": 9, "login": {"api_key": "hunter2", "user": "x"}}')
    assert commit(run, "--config", str(run / "run.json"), "--skip", "login") == 0
    assert claim(run).run_config == {"max_tokens": 9}


@pytest.mark.parametrize("text", ['{"a": NaN}', '{"a": 1, "a": 2}', '{"a.b": 1, "a": {"b": 2}}', "[1]", "{"])
def test_ambiguous_settings_are_refused(text):
    with pytest.raises(LedgerError):
        parse_settings(text)


@pytest.mark.parametrize("extra, code", [
    ((), None),                                 # says nothing about code
    (("--no-code", "by hand"), "model.py"),     # contradicts itself
    (("--code-sha", "abc"), None),
    (("--set", "seed"), "model.py"),
    (("--set", "x=NaN"), "model.py"),
    ((), "missing.py"),
])
def test_bad_commits_are_refused(run, extra, code):
    assert commit(run, *extra, code=code) == 2


def test_no_code_is_recorded(run):
    assert commit(run, "--no-code", "Read from a paper record.", code=None) == 0
    assert claim(run).no_code == "Read from a paper record."


@pytest.mark.skipif(sys.platform == "win32", reason="file locking is POSIX only")
def test_log_is_locked_while_it_is_read_and_extended(run, monkeypatch):
    import fcntl
    from attest import ledger
    seen, real = [], ledger.read_records

    def read_and_try_the_lock(path):
        with open(path) as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(path)
        return real(path)

    monkeypatch.setattr(ledger, "read_records", read_and_try_the_lock)
    assert commit(run) == 0 and len(seen) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="file locking is POSIX only")
def test_parallel_commits_keep_the_chain_whole(run):
    procs = [subprocess.Popen(
        [sys.executable, "-m", "attest", "commit", "--ledger", str(run / "log.jsonl"), "--id", f"seed-{i}",
         "--record", "Report", "--text", "t", "--code", str(run / "model.py"), "--set", f"seed={i}"],
        cwd=ROOT, stdout=subprocess.DEVNULL) for i in range(12)]
    assert [p.wait(timeout=60) for p in procs] == [0] * 12
    records, _, length = read_records(str(run / "log.jsonl"))
    assert length == 13 and sum(kind == "Claim" for kind, _ in records) == 12
