"""SARIF 2.1.0 reporter contract (GitHub code-scanning native)."""

from __future__ import annotations

import io
import json
import pathlib
import tomllib
from collections import Counter
from urllib.parse import urljoin

import pytest

from schemafit import __version__
from schemafit.cli import main
from schemafit.linter import lint_multi
from schemafit.live import LiveResult
from schemafit.report import _sarif_uri, format_sarif, format_sarif_multi


def test_runtime_version_matches_pyproject():
    # The CLI `--version` and SARIF `tool.driver.version` both import
    # `schemafit.__version__`; a release must not identify itself with a stale
    # version number that drifts from the packaged metadata.
    pyproject = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"
    meta = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert __version__ == meta["project"]["version"]


def test_sarif_is_valid_2_1_0_document():
    results = lint_multi(
        {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}, ["anthropic"]
    )
    doc = json.loads(format_sarif(results, uri="order.json"))
    assert doc["version"] == "2.1.0"
    assert "$schema" in doc and "sarif" in doc["$schema"]
    driver = doc["runs"][0]["tool"]["driver"]
    assert driver["name"] == "schemafit"
    assert driver["version"] == __version__


def test_sarif_bad_schema_has_error_result_with_ruleid_and_helpuri():
    results = lint_multi(
        {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}}, ["anthropic"]
    )
    run = json.loads(format_sarif(results, uri="order.json"))["runs"][0]
    assert run["results"], "expected at least one SARIF result"
    r0 = next(r for r in run["results"] if r["ruleId"] == "anthropic-no-minimum")
    assert r0["level"] == "error"
    assert r0["message"]["text"]
    rule = run["tool"]["driver"]["rules"][r0["ruleIndex"]]
    assert rule["id"] == "anthropic-no-minimum"
    assert rule["helpUri"].startswith("http")
    loc = r0["locations"][0]
    assert loc["logicalLocations"][0]["fullyQualifiedName"].startswith("#/")
    assert loc["physicalLocation"]["artifactLocation"]["uri"] == "order.json"


def test_sarif_clean_schema_is_valid_with_empty_results():
    # NEW FAILURE MODE: a clean schema must still emit a *valid* SARIF doc with
    # an empty results array and a present run/driver — never crash, never omit
    # the run (a code-scanning upload of an empty-but-valid run clears old alerts).
    clean = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"n": {"type": "string"}},
        "required": ["n"],
    }
    doc = json.loads(format_sarif_multi({"clean.json": lint_multi(clean, ["openai", "anthropic"])}))
    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert run["results"] == []
    assert run["tool"]["driver"]["name"] == "schemafit"


def test_sarif_warning_level_for_gemini_ignored_keyword():
    # Gemini ignores minLength: a *warning* -> SARIF level "warning".
    results = lint_multi(
        {"type": "object", "properties": {"s": {"type": "string", "minLength": 1}}},
        ["gemini"],
    )
    run = json.loads(format_sarif(results))["runs"][0]
    assert run["results"], "expected a gemini warning result"
    assert {r["level"] for r in run["results"]} == {"warning"}


def test_sarif_stdin_path_renders_as_stdin_uri(tmp_path, capsys):
    schema = {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}
    # exercise the mapping of "-" in format_sarif_multi via the CLI stdin path
    import io
    import sys

    old_stdin = sys.stdin
    sys.stdin = io.StringIO(json.dumps(schema))
    try:
        rc = main(["lint", "-", "--provider", "anthropic", "--format", "sarif"])
    finally:
        sys.stdin = old_stdin
    out = capsys.readouterr().out
    assert rc == 1
    doc = json.loads(out)
    uris = {
        loc["physicalLocation"]["artifactLocation"]["uri"]
        for r in doc["runs"][0]["results"]
        for loc in r["locations"]
    }
    assert uris == {"%3Cstdin%3E"}


def test_sarif_tells_standard_input_from_a_file_named_stdin(monkeypatch, tmp_path, capsys):
    bad = json.dumps({"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}})
    (tmp_path / "stdin").write_text(bad, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(bad))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    argv = ["lint", "-", "stdin", "--provider", "anthropic", "--live-verify", "--format", "sarif"]
    assert main(argv) == 1
    (run,) = json.loads(capsys.readouterr().out)["runs"]
    places = [r["locations"][0]["physicalLocation"]["artifactLocation"] for r in run["results"]]
    base = "file:///work/"  # "./stdin" and "stdin" would lead to the same file
    found = Counter(urljoin(base, place["uri"]) for place in places)
    assert found == {base + "%3Cstdin%3E": 2, base + "stdin": 2}
    assert [e["uri"] for e in run["properties"]["live_verify"]] == ["%3Cstdin%3E", "stdin"]


def test_sarif_uri_normalizes_separators_and_encodes_unsafe_chars():
    # Backslashes become forward slashes (path separators kept literal); spaces,
    # '#', '?', '%' and other URI-unsafe chars are percent-encoded so the
    # artifactLocation.uri is a valid RFC 3986 reference for SARIF consumers.
    results = lint_multi(
        {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}, ["anthropic"]
    )
    run = json.loads(format_sarif(results, uri=r"sub dir\a#b.json"))["runs"][0]
    uris = {
        loc["physicalLocation"]["artifactLocation"]["uri"]
        for r in run["results"]
        for loc in r["locations"]
    }
    assert uris == {"sub%20dir/a%23b.json"}


def test_cli_format_sarif_preserves_exit_codes(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "object", "properties": {"n": {"minLength": 1}}}))
    rc = main(["lint", str(bad), "--provider", "anthropic", "--format", "sarif"])
    out = capsys.readouterr().out
    assert rc == 1  # exit-code contract preserved under SARIF
    assert json.loads(out)["version"] == "2.1.0"

    good = tmp_path / "good.json"
    good.write_text(
        json.dumps(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"n": {"type": "string"}},
                "required": ["n"],
            }
        )
    )
    rc2 = main(["lint", str(good), "--provider", "openai,anthropic,gemini", "--format", "sarif"])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert json.loads(out2)["runs"][0]["results"] == []


# --- --live-verify ---------------------------------------------------------------

_CLEAN = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"n": {"type": "string"}},
    "required": ["n"],
}


def _sarif_run(tmp_path, capsys, schema, provider, *args):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    rc = main(["lint", str(path), "--provider", provider, "--format", "sarif", *args])
    return rc, json.loads(capsys.readouterr().out)["runs"][0]


def _inject(monkeypatch, **fields):
    """Answer for the provider with a fixed result, as if a request had been sent."""
    monkeypatch.setattr(
        "schemafit.cli.verify_providers",
        lambda schema, providers: {p: LiveResult(p, client=p, **fields) for p in providers},
    )


@pytest.mark.parametrize(
    ("schema", "rule_ids"),
    [(_CLEAN, set()), ({**_CLEAN, "required": []}, {"openai-all-properties-required"})],
)
def test_sarif_says_that_nothing_was_sent_without_a_key(
    monkeypatch, tmp_path, capsys, schema, rule_ids
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rc, run = _sarif_run(tmp_path, capsys, schema, "openai,cohere", "--live-verify")
    assert rc == (1 if rule_ids else 0)
    assert rule_ids <= {r["ruleId"] for r in run["results"]}
    assert not any("confirmed_by_provider" in r["properties"] for r in run["results"])
    assert not any(r["properties"]["kind"] in ("drift", "live-rejection") for r in run["results"])
    openai, cohere = run["properties"]["live_verify"]
    assert openai == {
        "uri": _sarif_uri(str(tmp_path / "schema.json")),
        "provider": "openai",
        "confirmed_by_provider": None,
        "client": "mock",
        "verdict": "not_sent",
        "detail": "no request was sent to openai: OPENAI_API_KEY is not set",
    }
    assert (cohere["provider"], cohere["client"]) == ("cohere", "mock")


def test_sarif_without_live_verify_has_no_live_block(tmp_path, capsys):
    rc, run = _sarif_run(tmp_path, capsys, _CLEAN, "openai")
    assert rc == 0
    assert "properties" not in run


def test_sarif_shows_a_request_error_and_the_message(monkeypatch, tmp_path, capsys):
    detail = "HTTP 400: Invalid max_tokens"
    _inject(monkeypatch, accepted=None, detail=detail, request_error=True)
    rc, run = _sarif_run(tmp_path, capsys, _CLEAN, "anthropic", "--live-verify")
    assert rc == 1
    (result,) = run["results"]
    assert (result["ruleId"], result["level"]) == ("anthropic-request-error", "error")
    assert result["message"]["text"].endswith(detail)
    assert "confirmed_by_provider" not in result["properties"]
    (live,) = run["properties"]["live_verify"]
    assert (live["verdict"], live["confirmed_by_provider"]) == ("request_error", None)
    assert live["detail"] == detail


def test_sarif_drift_finding_includes_ruleid_and_doc_url(monkeypatch, tmp_path, capsys):
    """A provider refuses a schema the static check passed: a drift result, with the
    doc_url both in the rule's helpUri and in the result's properties.
    """
    _inject(monkeypatch, accepted=False, detail="HTTP 400: injected refusal")
    rc, run = _sarif_run(tmp_path, capsys, _CLEAN, "openai", "--live-verify")
    assert rc == 1
    (drift,) = run["results"]
    assert drift["ruleId"] == "openai-drift"
    assert drift["properties"]["confirmed_by_provider"] is False
    assert drift["properties"]["doc_url"].startswith("https://developers.openai.com/")
    rule = run["tool"]["driver"]["rules"][drift["ruleIndex"]]
    assert rule["helpUri"] == drift["properties"]["doc_url"]
