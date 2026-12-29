#!/usr/bin/env python3
"""Reproduce the schemafit real-world benchmark.

Runs `schemafit lint` over a directory of JSON Schema files with the rules of all
five providers and prints the totals (schemas with an error, errors per provider, top
keywords). This is a static check against the providers' published rules. No schema is
sent to a provider.

The totals are printed only for a complete run. If an input cannot be read, a provider
result is missing, or two inputs are the same schema, the script names the files, prints
no totals and exits 1. Lint findings are results, not problems.

Usage:
    pip install schemafit
    python benchmarks/run.py path/to/schemas/   # a dir of *.json schema files

The 50 schemas behind benchmarks/RESULTS.md are NOT vendored (they belong to
their upstream projects); every source is listed with a raw URL in
benchmarks/sources.tsv so you can audit or re-fetch them. Point this script at
your OWN tool/output schemas to see which published rules they break.
"""
from __future__ import annotations

import collections
import glob
import json
import os
import subprocess
import sys

PROVIDERS = ["openai", "anthropic", "gemini", "mistral", "cohere"]


def run_schemafit(path: str, report: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["schemafit", "lint", path, "--provider", ",".join(PROVIDERS), "--format", report],
        capture_output=True, text=True,
    )


def read_schema(path: str) -> str:
    """The schema in one fixed layout, so that equal schemas give equal text."""
    with open(path, encoding="utf-8") as fh:
        schema = json.load(fh)
    if not isinstance(schema, dict | bool):
        raise ValueError("not a schema: neither a JSON object nor true or false")
    return json.dumps(schema, sort_keys=True)


def checked(findings: object) -> list[dict]:
    """``findings``, if it is a list of findings with the two fields the totals count."""
    if not isinstance(findings, list):
        raise ValueError("'findings' is not a list")
    for finding in findings:
        known = finding["severity"] in ("error", "warning")
        if not known or not isinstance(finding["keyword"], str):
            raise ValueError(f"{finding!r} is not a finding")
    return findings


def lint(path: str) -> dict[str, list[dict]]:
    """The findings of every provider. Raises ValueError if any result is missing, or if the
    report is about another file or does not fit the exit code."""
    p = run_schemafit(path, "json")
    try:
        if p.returncode not in (0, 1):  # 1 means that there are errors: a valid result
            raise ValueError(f"exit code {p.returncode}")
        ((name, entry),) = json.loads(p.stdout).items()
        if name != path:
            raise ValueError(f"the report is about {name!r}")
        findings = {prov: checked(entry[prov]["findings"]) for prov in PROVIDERS}
        errors = sum(f["severity"] == "error" for found in findings.values() for f in found)
        if p.returncode != bool(errors):
            raise ValueError(f"exit code {p.returncode} with {errors} errors")
        return findings
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        raise ValueError(
            f"no complete result from schemafit ({type(exc).__name__}: {exc}) {p.stderr[-300:]}"
        ) from exc


def schemafit_version(path: str) -> str:
    """The version of the command that is measured, which can differ from an installed
    package of this Python. Its SARIF report carries it."""
    return json.loads(run_schemafit(path, "sarif").stdout)["runs"][0]["tool"]["driver"]["version"]


def main(schema_dir: str) -> int:
    files = sorted(glob.glob(os.path.join(schema_dir, "*.json")))
    if not files:
        print(f"no *.json schemas found in {schema_dir!r}", file=sys.stderr)
        return 2
    first_with: dict[str, str] = {}  # schema -> the first file that holds it
    results: list[dict[str, list[dict]]] = []
    problems = []
    for fn in files:
        try:
            first = first_with.setdefault(read_schema(fn), fn)
            if first != fn:
                raise ValueError(f"the same schema as {first}")
            results.append(lint(fn))
        except (OSError, ValueError, RecursionError) as exc:
            problems.append(f"{fn}: {exc}")
    if problems:
        print("stopped, no totals:", *problems, sep="\n  ", file=sys.stderr)
        return 1

    err_kw = collections.Counter()
    prov_err = collections.Counter()
    fail_any = clean_all = 0
    for r in results:
        errs = {
            prov: [f for f in fs if f["severity"] == "error"] for prov, fs in r.items()
        }
        prov_err.update(prov for prov in PROVIDERS if errs[prov])
        err_kw.update(f["keyword"] for fs in errs.values() for f in fs)
        fail_any += any(errs.values())
        clean_all += not any(r.values())
    n = len(first_with)
    completed = sum(len(r) for r in results)
    print(f"schemafit version: {schemafit_version(files[0])}")
    print(f"schemas: {n} distinct")
    print(f"provider results: {completed} completed ({len(PROVIDERS)} per schema)")
    print("static check against published rules; nothing was sent to a provider")
    print(f"error for >=1 provider: {fail_any} ({100*fail_any//n}%)")
    print(f"no finding for any of the five: {clean_all} ({100*clean_all//n}%)")
    print("per-provider errors:", dict(prov_err))
    print("top error keywords:", err_kw.most_common(8))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "schemas"))
