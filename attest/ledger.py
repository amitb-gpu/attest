"""Claim ledger: deterministic combination of check results.

Verdict precedence for a headline:
  FAILED > REVIEW/UNRESOLVABLE > VERIFIED
A missing provenance entry is REVIEW/UNRESOLVABLE, never FAILED
on its own, and never VERIFIED by assumption.

Two things live here:
- Ledger: a snapshot of one run's check results (`attest check`).
- The record log: code versions, claims and defects (`attest impact`),
  one JSON object per line, append-only, each line hashed over the one
  before it. The chain shows edits and reordering; it cannot show that
  lines were cut from the end, so quote the head hash with any result.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field

try:
    import fcntl  # POSIX only: without it, do not append from two runs at once
except ImportError:
    fcntl = None


@dataclass(frozen=True)
class CheckResult:
    name: str
    verdict: str  # VERIFIED, FAILED, REVIEW, UNRESOLVABLE, NO-SIGMA
    evidence: str
    artifact: str = ""
    artifact_sha256: str = ""
    code_version: str = "attest-0.1.0"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def headline(results) -> str:
    verdicts = {r.verdict for r in results}
    if "FAILED" in verdicts:
        return "FAILED"
    if verdicts & {"REVIEW", "UNRESOLVABLE", "NO-SIGMA"}:
        return "REVIEW"
    if verdicts == {"VERIFIED"}:
        return "VERIFIED"
    return "REVIEW"


@dataclass
class Ledger:
    run_id: str
    headline: str
    checks: list
    notes: list

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "headline": self.headline,
            "checks": [asdict(c) for c in self.checks],
            "notes": self.notes,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)


def build_ledger(run_id: str, results, notes=None) -> Ledger:
    return Ledger(
        run_id=run_id,
        headline=headline(results),
        checks=list(results),
        notes=list(notes or []),
    )


STATUSES = ("PRESENT", "CHANGED", "FIXED", "NOT_APPLICABLE", "UNDETERMINED")
GENESIS = "0" * 64
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # ids become file names
_RULE = re.compile(r"\s*([A-Za-z_][\w.]*)\s*(==|!=|<=|>=|<|>|\bin\b)\s*(.+?)\s*")


class LedgerError(ValueError):
    """A record is malformed, or the record log does not verify."""


def _need(ok, message):
    if not ok:
        raise LedgerError(message)


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_rule(rule: str):
    """Split `field op literal` (the literal is JSON), e.g. `mode != "off"` or `name in ["a", "b"]`."""
    m = _RULE.fullmatch(rule)
    _need(m, f"cannot read rule: {rule!r}")
    name, op, text = m.groups()
    try:
        literal = json.loads(text)
    except ValueError:
        raise LedgerError(f"rule value must be JSON (quote strings): {rule!r}") from None
    if op == "in":
        ok = isinstance(literal, list) and literal and all(isinstance(x, str) for x in literal)
        _need(ok, f"`in` needs a list of strings: {rule!r}")
        return name, op, literal
    _need(isinstance(literal, (str, bool, int, float)), f"rule value must be a scalar: {rule!r}")
    _need(op in ("==", "!=") or is_number(literal), f"{op} needs a number: {rule!r}")
    return name, op, literal


@dataclass(frozen=True)
class CodeVersion:
    sha256: str
    label: str = ""
    date: str = ""

    def __post_init__(self):
        _need(_SHA256.fullmatch(self.sha256), f"not a lowercase sha256: {self.sha256!r}")


@dataclass(frozen=True)
class Claim:
    id: str
    record: str
    text: str
    code_versions: list = field(default_factory=list)
    run_config: dict = field(default_factory=dict)
    no_code: str = ""  # why we know the work used none of this code; empty if it did, or if unknown
    artifacts: dict = field(default_factory=dict)  # result file name -> sha256
    recorded_at: str = field(default="", compare=False)  # set by `attest commit`, when the result was made

    def __post_init__(self):
        _need(_ID.fullmatch(self.id), f"bad claim id: {self.id!r}")
        _need(isinstance(self.no_code, str), f"{self.id}: no_code must be the reason, in words")
        _need(not (self.no_code and self.code_versions), f"{self.id}: has both no_code and code versions")
        _need(isinstance(self.run_config, dict), f"{self.id}: run_config must be key-value settings")
        for sha in [*self.code_versions, *self.artifacts.values()]:
            _need(_SHA256.fullmatch(sha), f"{self.id}: not a lowercase sha256: {sha!r}")


@dataclass(frozen=True)
class Defect:
    id: str
    title: str
    effect: str
    status_by_version: dict = field(default_factory=dict)
    active_when: str = ""    # true: the defect was active; false: it was not
    possible_when: str = ""  # false: it was not active; true: it may have been. If set, only this can clear it

    def __post_init__(self):
        _need(_ID.fullmatch(self.id), f"bad defect id: {self.id!r}")
        for sha, status in self.status_by_version.items():
            _need(_SHA256.fullmatch(sha), f"{self.id}: not a lowercase sha256: {sha!r}")
            _need(status in STATUSES, f"{self.id}: unknown status {status!r}")
        for rule in (self.active_when, self.possible_when):
            if rule:
                parse_rule(rule)


@dataclass(frozen=True)
class Withdrawal:
    """Takes the claim with this id out of the results, for good. The claim stays in the log."""
    id: str
    reason: str
    recorded_at: str = field(default="", compare=False)

    def __post_init__(self):
        _need(_ID.fullmatch(self.id), f"bad claim id: {self.id!r}")
        _need(isinstance(self.reason, str) and self.reason.strip(), f"{self.id}: a withdrawal needs a reason")


RECORD_TYPES = {c.__name__: c for c in (CodeVersion, Claim, Defect, Withdrawal)}


def record_key(record):
    return type(record).__name__, getattr(record, "id", None) or record.sha256


def _entry_hash(entry: dict) -> str:
    body = {k: entry[k] for k in ("seq", "prev", "type", "data")}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_records(path: str):
    """Verify the chain. Return ({(type, key): record}, head hash, length).

    A later record with the same key replaces the earlier one in the result;
    both stay in the file.
    """
    records, head, seq = {}, GENESIS, 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
                ok = entry["seq"] == seq and entry["prev"] == head and entry["hash"] == _entry_hash(entry)
                _need(ok, "chain is broken")
                record = RECORD_TYPES[entry["type"]](**entry["data"])
            except (KeyError, TypeError, ValueError) as exc:
                raise LedgerError(f"{path}, line {seq + 1}: not a valid record ({exc})") from None
            records[record_key(record)] = record
            head, seq = entry["hash"], seq + 1
    return records, head, seq


def append_records(path: str, new, replace=True) -> int:
    """Append records, never rewriting a line. Unchanged records are skipped.

    A changed record replaces the earlier one for later readers, except that
    - a claim recorded by `attest commit` is replaced only by another commit;
    - with replace=False, a changed claim is an error and a code version
      already on record keeps its label and date;
    - a withdrawal is final, and a withdrawn claim cannot be changed.
    """
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)  # held until the file closes
        current, head, seq = read_records(path)
        lines = []
        for record in new:
            old = current.get(record_key(record))
            if old == record or (old and not replace and isinstance(record, CodeVersion)):
                continue
            if isinstance(record, Withdrawal):
                _need(("Claim", record.id) in current, f"no such claim in the log: {record.id}")
                _need(not old, f"claim {record.id} is already withdrawn, for another reason")
            if isinstance(record, Claim):
                _need(("Withdrawal", record.id) not in current, f"claim {record.id} was withdrawn; use a new id")
            if old and isinstance(record, Claim):
                _need(replace and (record.recorded_at or not old.recorded_at),
                      f"claim {record.id} is already recorded with other details")
            entry = {"seq": seq, "prev": head, "type": type(record).__name__, "data": asdict(record)}
            entry["hash"] = head = _entry_hash(entry)
            current[record_key(record)] = record
            lines.append(json.dumps(entry, sort_keys=True, allow_nan=False) + "\n")
            seq += 1
        fh.write("".join(lines))
    return len(lines)
