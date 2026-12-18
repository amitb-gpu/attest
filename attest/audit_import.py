"""Build ledger records from an audit folder of CSV files.

ENGINE_INVENTORY.csv  sha256, version, earliest_mtime
DEFECT_MATRIX.csv     sha256, defect, status (and row_type; only ENGINE rows are used)
claims.csv            optional, for claims not recorded with `attest commit`: id, record, claim, code_versions (`;` between hashes), run_config (JSON),
                      and optionally no_code (the reason we know no code was used)
defects.csv           optional: id, title, effect, active_when, and optionally possible_when

Any other column or file is ignored, including file locations, line numbers
and the audit's own conclusions.
"""
from __future__ import annotations

import csv
import os

from .commit import parse_settings, refuse_secrets
from .ledger import Claim, CodeVersion, Defect, LedgerError


def _rows(folder, name, columns, optional=False):
    path = os.path.join(folder, name)
    if optional and not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = set(columns) - set(reader.fieldnames or [])
        if missing:
            raise LedgerError(f"{name}: missing columns {sorted(missing)}")
        return list(reader)


def load_audit(folder: str):
    """Return (records, number of defect rows skipped)."""
    versions = [
        CodeVersion(r["sha256"], r["version"], r["earliest_mtime"])
        for r in _rows(folder, "ENGINE_INVENTORY.csv", ("sha256", "version", "earliest_mtime"))
    ]

    statuses, skipped = {}, 0
    for r in _rows(folder, "DEFECT_MATRIX.csv", ("sha256", "defect", "status")):
        if r.get("row_type", "ENGINE") != "ENGINE":
            skipped += 1
            continue
        by_version = statuses.setdefault(r["defect"], {})
        if by_version.setdefault(r["sha256"], r["status"]) != r["status"]:
            raise LedgerError(f"DEFECT_MATRIX.csv: two statuses for {r['defect']} in {r['sha256']}")

    about = {r["id"]: r for r in _rows(folder, "defects.csv", ("id", "title", "effect", "active_when"), True)}
    unknown = set(about) - set(statuses)
    if unknown:
        raise LedgerError(f"defects.csv: not in the matrix: {sorted(unknown)}")
    defects = []
    for defect_id, by_version in statuses.items():
        a = about.get(defect_id, {})
        defects.append(Defect(
            defect_id, a.get("title") or defect_id, a.get("effect") or "(effect not recorded)",
            by_version, a.get("active_when") or "", a.get("possible_when") or "",
        ))

    claims, seen = [], set()
    for r in _rows(folder, "claims.csv", ("id", "record", "claim", "code_versions", "run_config"), True):
        if r["id"] in seen:
            raise LedgerError(f"claims.csv: duplicate id {r['id']}")
        seen.add(r["id"])
        try:
            config = parse_settings(r["run_config"] or "{}")
            refuse_secrets(config)
        except LedgerError as exc:
            raise LedgerError(f"claims.csv: {r['id']}: {exc}") from None
        hashes = [h.strip() for h in r["code_versions"].split(";") if h.strip()]
        claims.append(Claim(r["id"], r["record"], r["claim"], hashes, config, (r.get("no_code") or "").strip()))
    return versions + defects + claims, skipped
