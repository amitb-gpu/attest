"""Record a claim when its result is made: code hash, settings, result files."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

from .ledger import Claim, CodeVersion, LedgerError, sha256_file

# The log can never forget a line, so refuse a setting that looks like a secret.
_SECRET = re.compile(r"passw|secret|credential|(api|access|private)_?key|token$", re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pairs(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise LedgerError("a setting appears twice")
    return out


def _not_finite(text):
    raise LedgerError(f"{text} cannot be recorded; leave the setting out")


def parse_settings(text: str, skip=()) -> dict:
    """Read a JSON object. Nested names are joined with dots: {"a": {"b": 1}} -> a.b"""
    try:
        data = json.loads(text, object_pairs_hook=_pairs, parse_constant=_not_finite)
    except LedgerError:
        raise
    except ValueError as exc:
        raise LedgerError(f"settings are not JSON ({exc})") from None
    if not isinstance(data, dict):
        raise LedgerError("settings must be a JSON object")
    flat = {}

    def add(prefix, value):
        if prefix in skip:
            return
        if isinstance(value, dict) and value:
            for key, inner in value.items():
                add(f"{prefix}.{key}" if prefix else key, inner)
        elif prefix in flat:
            raise LedgerError(f"two settings are both called {prefix}")
        elif prefix:
            flat[prefix] = value

    add("", data)
    return flat


def refuse_secrets(settings: dict):
    found = [name for name in settings if any(_SECRET.search(part) for part in name.split("."))]
    if found:
        raise LedgerError(f"these settings look like secrets: {', '.join(found)}; leave them out with --skip")


def _hash_by_name(paths) -> dict:
    out = {}
    for path in paths:
        name = os.path.basename(path)  # never record where a file lives
        if name in out:
            raise LedgerError(f"two result files are both called {name}")
        out[name] = sha256_file(path)
    return out


def build_commit(claim_id, record, text, code=(), code_sha=(), label="", config=None, set_values=(),
                 skip=(), artifacts=(), no_code="", now=None):
    """Return the records for one result: its code versions, then the claim."""
    if not (code or code_sha or no_code):
        raise LedgerError("give the code that ran (--code or --code-sha), or --no-code with the reason")
    settings = {}
    if config:
        with open(config, encoding="utf-8") as fh:
            settings = parse_settings(fh.read(), skip)
    for item in set_values:
        name, eq, raw = item.partition("=")
        if not eq or not name:
            raise LedgerError(f"--set needs NAME=VALUE, got {item!r}")
        try:
            value = json.loads(raw, parse_constant=_not_finite)
        except LedgerError:
            raise
        except ValueError:
            value = raw  # plain text
        if name in settings and settings[name] != value:
            raise LedgerError(f"{name} is {settings[name]!r} in the settings file but {value!r} in --set")
        settings[name] = value
    refuse_secrets(settings)

    hashes = _hash_by_name(artifacts)
    for source in code:
        for result in artifacts:
            if os.stat(source).st_mtime_ns > os.stat(result).st_mtime_ns:
                raise LedgerError(
                    f"{os.path.basename(source)} changed after {os.path.basename(result)} was written, so it may "
                    "not be the code that ran; if you know the right hash, give it with --code-sha")

    now = now or utc_now()
    shas = list(dict.fromkeys([*(sha256_file(p) for p in code), *code_sha]))
    versions = [CodeVersion(sha, label, now) for sha in shas]
    return versions + [Claim(claim_id, record, text, shas, settings, no_code.strip(), hashes, now)]
