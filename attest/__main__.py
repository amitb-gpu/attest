"""Attest CLI.

python3 -m attest check --provenance X --history Y --engine-sha Z [--out ledger.json]
python3 -m attest import-audit --dir FOLDER --out records.jsonl
python3 -m attest impact --ledger records.jsonl (--defect ID ... | --all) --out FOLDER
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict

from .audit_import import load_audit
from .checks.elsd import run_elsd_checks
from .checks.impact import IMPACT_CLASSES, NEEDS_ERRATUM, overall_class, run_impact_checks
from .ledger import LedgerError, append_records, build_ledger, read_records
from .report import render_erratum, render_impact_markdown


def _import_audit(args) -> int:
    records, skipped = load_audit(args.dir)
    added = append_records(args.out, records)
    print(f"{args.out}: {added} records added, {len(records) - added} unchanged")
    if skipped:
        print(f"skipped {skipped} defect rows that are not about a code version")
    return 0


def _impact(args) -> int:
    records, head, _ = read_records(args.ledger)
    by_type = {"CodeVersion": {}, "Claim": {}, "Defect": {}}
    for (kind, key), record in records.items():
        by_type[kind][key] = record
    claims, all_defects = list(by_type["Claim"].values()), by_type["Defect"]
    wanted = list(all_defects) if args.all else list(dict.fromkeys(args.defect))
    unknown = [d for d in wanted if d not in all_defects]
    if unknown:
        raise LedgerError(f"no such defect in the ledger: {', '.join(unknown)}")
    if not claims or not wanted:
        raise LedgerError("the ledger holds no claims or no defects")
    if os.path.isdir(args.out) and os.listdir(args.out):
        raise LedgerError(f"{args.out} is not empty; old drafts could be mistaken for new ones")

    defects = [all_defects[d] for d in wanted]
    by_claim = {c.id: run_impact_checks([c], defects, by_type["CodeVersion"]) for c in claims}
    overall = {cid: overall_class(rs) for cid, rs in by_claim.items()}

    def write(name, text):
        with open(os.path.join(args.out, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    os.makedirs(os.path.join(args.out, "errata"), exist_ok=True)
    write("IMPACT.md", render_impact_markdown(claims, defects, by_claim, head))
    write("IMPACT.json", json.dumps({
        "ledger_head": head,
        "defects": wanted,
        "overall": overall,
        "results": [asdict(r) for rs in by_claim.values() for r in rs],
    }, indent=2) + "\n")
    for c in claims:
        exposed = [r for r in by_claim[c.id] if r.verdict in NEEDS_ERRATUM]
        if exposed:
            write(os.path.join("errata", f"{c.id}.md"), render_erratum(c, all_defects, exposed))
    for cls in IMPACT_CLASSES:
        print(f"{cls}: {list(overall.values()).count(cls)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="attest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="check an ELSD artifact set")
    chk.add_argument("--provenance", required=True)
    chk.add_argument("--history", default=None)
    chk.add_argument("--engine-sha", default="")
    chk.add_argument("--run-id", default="")
    chk.add_argument("--out", default=None)
    imp = sub.add_parser("import-audit", help="build ledger records from audit CSV files")
    imp.add_argument("--dir", required=True)
    imp.add_argument("--out", required=True)
    act = sub.add_parser("impact", help="which claims rest on code with a known defect")
    act.add_argument("--ledger", required=True)
    which = act.add_mutually_exclusive_group(required=True)
    which.add_argument("--defect", action="append")
    which.add_argument("--all", action="store_true")
    act.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    if args.cmd in ("import-audit", "impact"):
        try:
            return (_import_audit if args.cmd == "import-audit" else _impact)(args)
        except (LedgerError, OSError) as exc:
            print(f"attest {args.cmd}: {exc}", file=sys.stderr)
            return 2

    results = run_elsd_checks(args.provenance, args.history, args.engine_sha, args.run_id)
    run_id = args.run_id
    if not run_id:
        # run_id is taken from the provenance file by the source-agreement check;
        # fall back to the first check's evidence is not needed for the ledger
        # headline, so use the provenance run_id via a re-read here.
        import json as _json
        with open(args.provenance, encoding="utf-8") as fh:
            run_id = _json.load(fh).get("run_id", "")
    ledger = build_ledger(
        run_id,
        results,
        notes=[
            "Attest never computes a number; checks read artifact fields only.",
            "History is trajectory shape only, never the authoritative energy source.",
            "An engine abstain on budget is REVIEW, not VERIFIED and not FAILED.",
        ],
    )
    out = ledger.to_json()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(out + "\n")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
