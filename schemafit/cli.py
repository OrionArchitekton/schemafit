"""schemafit command-line interface.

Commands:
  lint <schema.json> --provider openai[,anthropic,gemini]   # exit 1 on violations
        [--format human|json|sarif] [--strict] [--live-verify]
  repair <schema.json> --provider <p> [--out fixed.json]
  providers
  demo                                                       # hermetic proof
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from dataclasses import replace

from . import __version__, report
from .linter import PROVIDERS, has_errors, lint, lint_multi, load_rule_pack
from .live import LiveResult, resolve_drift_doc_url, verify_providers
from .model import Finding
from .repair import repair

# A schema that is valid for OpenAI but deliberately trips Anthropic (numeric range)
# and Cohere, and warns on Gemini (lengths). Used by `demo` for a hermetic proof.
DEMO_BAD_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 50},
        "email": {"type": "string", "format": "email"},
        "age": {"type": "integer", "minimum": 0, "maximum": 120},
        "status": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
    "required": ["name", "email", "age", "status"],
}


def _load_schema(path: str) -> object:
    if path == "-":
        # Read it like a file. In a C locale, as in many containers, Python would let broken
        # UTF-8 through, and in others it expects another encoding.
        if isinstance(sys.stdin, io.TextIOWrapper):
            sys.stdin.reconfigure(encoding="utf-8", errors="strict")
        return json.load(sys.stdin)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


_UNREADABLE = (OSError, json.JSONDecodeError, UnicodeDecodeError)


def _say_unreadable(path: str, exc: Exception) -> None:
    what = "not UTF-8 text: " if isinstance(exc, UnicodeDecodeError) else ""
    print(f"error: cannot read schema {path!r}: {what}{exc}", file=sys.stderr)


def _parse_providers(spec: str) -> list[str]:
    provs = list(dict.fromkeys(p.strip() for p in spec.split(",") if p.strip()))
    if not provs:
        raise SystemExit("error: --provider requires at least one provider")
    for p in provs:
        if p not in PROVIDERS:
            raise SystemExit(f"error: unknown provider {p!r} (choose from {', '.join(PROVIDERS)})")
    return provs


def _live_finding(lr: LiveResult, *, had_static_error: bool) -> Finding | None:
    """The finding for a live check that must fail CI, or None.

    A refusal must surface as a first-class finding so that it appears in JSON and SARIF
    (not only in the exit code). Otherwise a static-pass / live-reject run exits 1 while
    emitting an EMPTY SARIF run, which GitHub code-scanning treats as "all clear" and
    can clear stale alerts. The mock and an abstaining provider refuse nothing.
    """
    doc_url = ""
    if lr.request_error:
        kind = "request-error"
        reason = (
            f"{lr.provider} refused the request, but its answer does not say, in a way "
            f"a program can rely on, that the schema is the cause. The schema is neither "
            f"confirmed nor refused. Read the message: {lr.detail}"
        )
    elif lr.accepted is not False:
        return None
    elif had_static_error:
        kind = "live-rejection"
        reason = f"Live provider verification rejected the schema ({lr.client}): {lr.detail}"
    else:
        # Rule-pack DRIFT (static PASS + live REJECT): the pack did not catch a
        # constraint that the provider enforces.
        kind = "drift"
        reason = (
            f"Rule-pack drift detected for {lr.provider}: live verification "
            f"rejected the schema but static pack had no errors. The pack may lag the "
            f"provider, or the schema may exceed a size limit the pack does not check "
            f"(client={lr.client}): {lr.detail}"
        )
        # use pure helper: first rules[].doc_url, never pack["doc"]
        try:
            doc_url = resolve_drift_doc_url(load_rule_pack(lr.provider))
        except Exception:
            doc_url = ""
    return Finding(
        provider=lr.provider,
        rule_id=f"{lr.provider}-{kind}",
        kind=kind,
        node_pointer="#",
        json_pointer="#",
        keyword="",
        reason=reason,
        severity="error",
        doc_url=doc_url,
        confirmed_by_provider=lr.accepted,
    )


def cmd_lint(args: argparse.Namespace) -> int:
    providers = _parse_providers(args.provider)
    all_results: dict[str, dict] = {}
    live_all: dict[str, dict[str, LiveResult]] = {}
    overall_fail = False
    paths = list(dict.fromkeys(args.schemas))  # asking twice could give two answers
    for path in paths:
        try:
            schema = _load_schema(path)
            results = lint_multi(schema, providers)
        except _UNREADABLE as exc:
            _say_unreadable(path, exc)
            return 2
        except RecursionError:
            print(f"error: schema {path!r} is too deeply nested to lint safely", file=sys.stderr)
            return 2

        live_results = None
        # `--live-verify` is opt-in by contract (README: "Leave --live-verify out of
        # default CI"). It is controlled solely by the explicit flag — never
        # auto-enabled by an implicit runtime probe such as /.dockerenv, which would
        # silently flip exit-code/output semantics for Docker/stdin consumers.
        live_verify = getattr(args, "live_verify", False)
        if live_verify:
            live_results = verify_providers(schema, providers)
            # Annotate each finding with its provider's live acceptance verdict.
            for prov, lr in live_results.items():
                static_findings = results[prov]
                results[prov] = [
                    replace(f, confirmed_by_provider=lr.accepted) for f in static_findings
                ]
                live_finding = _live_finding(lr, had_static_error=has_errors(static_findings))
                if live_finding is not None:
                    results[prov].append(live_finding)
            live_all[path] = live_results

        all_results[path] = results

        if args.strict:
            failed = any(findings for findings in results.values())
        else:
            failed = any(has_errors(findings) for findings in results.values())
        if live_verify:
            # Fail-closed: a provider that REFUSED the schema or the request fails CI,
            # even if the static pass would not have. Abstain and the mock do not.
            failed = failed or any(
                lr.accepted is False or lr.request_error for lr in live_all[path].values()
            )
        overall_fail = overall_fail or failed

        if args.format == "human":
            if len(paths) > 1:
                print(f"== {path} ==")
            print(report.format_human(results))
            if live_results is not None and live_verify:
                for prov in providers:
                    lr = live_results[prov]
                    print(
                        f"[{prov}] LIVE-VERIFY confirmed_by_provider={lr.accepted} "
                        f"client={lr.client} ({lr.detail})"
                    )

    if args.format == "json":
        print(report.format_json_multi(all_results, live_all or None))
    elif args.format == "sarif":
        print(report.format_sarif_multi(all_results, live_all or None))
    return 1 if overall_fail else 0


def cmd_repair(args: argparse.Namespace) -> int:
    if args.provider not in PROVIDERS:
        raise SystemExit(f"error: unknown provider {args.provider!r}")
    try:
        schema = _load_schema(args.schema)
        fixed, rep = repair(schema, args.provider)
    except _UNREADABLE as exc:
        _say_unreadable(args.schema, exc)
        return 2
    except RecursionError:
        print(
            f"error: schema {args.schema!r} is too deeply nested to repair safely",
            file=sys.stderr,
        )
        return 2
    rendered = json.dumps(fixed, indent=2)  # keep the input order: providers follow it
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(rendered + "\n")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(rendered)
    print(
        f"repair: auto_fixed={len(rep['auto_fixed'])} "
        f"lossy={len(rep['lossy'])} manual_required={len(rep['manual_required'])}",
        file=sys.stderr,
    )
    for tag, loss in rep["lossy_reasons"].items():
        print(f"  LOSSY {tag}: {loss}", file=sys.stderr)
    for tag, reason in rep["manual_reasons"].items():
        print(f"  MANUAL {tag}: {reason}", file=sys.stderr)
    return 0


def cmd_providers(_args: argparse.Namespace) -> int:
    for p in PROVIDERS:
        print(p)
    return 0


def cmd_demo(_args: argparse.Namespace) -> int:
    """Hermetic end-to-end proof of the spine: lint -> repair -> matrix."""
    print("== schemafit demo ==")
    before = lint(DEMO_BAD_SCHEMA, "anthropic")
    n_before = sum(1 for f in before if f.severity == "error")
    exit_before = 1 if has_errors(before) else 0
    print(f"PROVIDER=anthropic INPUT=demo-bad VIOLATIONS={n_before} EXIT={exit_before}")
    first = next((f for f in before if f.severity == "error"), None)
    if first:
        print(
            f"VIOLATION_PATH={first.json_pointer} "
            f"(keyword: {first.keyword} -> breaks a published anthropic rule)"
        )

    fixed, rep = repair(DEMO_BAD_SCHEMA, "anthropic")
    after = lint(fixed, "anthropic")
    n_after = sum(1 for f in after if f.severity == "error")
    exit_after = 1 if has_errors(after) else 0
    print(
        f"--- after `schemafit repair --provider anthropic` --- "
        f"VIOLATIONS={n_after} EXIT={exit_after} auto_fixed={len(rep['auto_fixed'])}"
    )

    matrix = lint_multi(DEMO_BAD_SCHEMA, list(PROVIDERS))
    rendered = " ".join(
        f"{p}={'FAIL' if has_errors(matrix[p]) else 'PASS'}" for p in PROVIDERS
    )
    print(f"MULTI: {rendered}")
    gem_warns = sum(1 for f in matrix["gemini"] if f.severity == "warning")
    print(f"NOTE: gemini portability warnings={gem_warns} (non-failing)")

    ok = has_errors(before) and not has_errors(after)
    print("PROOF_OK" if ok else "PROOF_FAILED")
    return 0 if ok else 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="schemafit",
        description="Provider-aware structured-output / JSON-Schema CI linter.",
    )
    parser.add_argument("--version", action="version", version=f"schemafit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_lint = sub.add_parser("lint", help="lint one or more schemas against one or more providers")
    p_lint.add_argument("schemas", nargs="+", help="schema JSON file(s) ('-' = stdin)")
    p_lint.add_argument(
        "--provider", required=True, help=f"comma list: {','.join(PROVIDERS)}"
    )
    p_lint.add_argument("--format", choices=("human", "json", "sarif"), default="human")
    p_lint.add_argument("--strict", action="store_true", help="also fail (exit 1) on warnings")
    p_lint.add_argument(
        "--live-verify",
        dest="live_verify",
        action="store_true",
        help=(
            "opt-in: send one request with the schema to each provider whose API key is "
            "in the env (OpenAI, Anthropic, Gemini). Without a key a mock client says that "
            "nothing was sent, and nothing is confirmed. Fails (exit 1) if the provider "
            "refuses the schema or the request (HTTP 400)."
        ),
    )
    p_lint.set_defaults(func=cmd_lint)

    p_rep = sub.add_parser("repair", help="emit a best-effort provider-valid variant")
    p_rep.add_argument("schema", help="path to a JSON schema file, or '-' for stdin")
    p_rep.add_argument(
        "--provider", required=True, help=f"one of: {'|'.join(PROVIDERS)}"
    )
    p_rep.add_argument("--out", help="write fixed schema here (default: stdout)")
    p_rep.set_defaults(func=cmd_repair)

    p_prov = sub.add_parser("providers", help="list supported providers")
    p_prov.set_defaults(func=cmd_providers)

    p_demo = sub.add_parser("demo", help="run a hermetic end-to-end proof")
    p_demo.set_defaults(func=cmd_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Names in a schema can have characters that this terminal cannot show.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    return args.func(args)
