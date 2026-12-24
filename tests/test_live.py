"""--live-verify: mock-default client, fail-closed, key-gated real selection."""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import urllib.error

import pytest

from schemafit import live
from schemafit.cli import main
from schemafit.linter import PROVIDERS
from schemafit.live import (
    LiveResult,
    MockProviderClient,
    RealHTTPClient,
    get_client,
    interpret_response,
    verify_providers,
)

_KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")

_GOOD = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"n": {"type": "string"}},
    "required": ["n"],
}
_BAD = {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}


@pytest.fixture(autouse=True)
def _no_provider_keys(monkeypatch):
    """Default every test to a key-free environment (CI/hermetic posture)."""
    for k in _KEYS:
        monkeypatch.delenv(k, raising=False)


def _write(tmp_path, obj):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


# --- what an HTTP status means, without a request -------------------------------

@pytest.mark.parametrize(
    ("status", "verdict"),
    [
        (200, "accepted"),
        (201, "accepted"),
        (400, "request_error"),  # the schema is refused only if the answer says so, see below
        # auth / quota / server -> abstain, never a false "rejected"
        (401, "abstained"),
        (403, "abstained"),
        (404, "abstained"),
        (429, "abstained"),
        (500, "abstained"),
        (529, "abstained"),
    ],
)
@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_interpret_response_by_status_alone(provider, status, verdict):
    result = interpret_response(provider, status)
    assert (result.verdict, result.client) == (verdict, provider)
    assert result.accepted is (True if verdict == "accepted" else None)


@pytest.mark.parametrize("accepted", [True, False])
def test_only_an_answer_from_a_provider_can_accept_or_refuse(accepted):
    with pytest.raises(ValueError, match="mock"):
        LiveResult("openai", accepted, "mock")
    with pytest.raises(ValueError, match="request error"):
        LiveResult("openai", accepted, "openai", request_error=True)


# --- no key: nothing is sent, so nothing is confirmed ---------------------------

def _lint(tmp_path, capsys, schema, *args, provider="anthropic"):
    """Run ``lint --live-verify --format json`` on one schema: (exit code, entry)."""
    argv = ["lint", _write(tmp_path, schema), "--provider", provider, "--live-verify"]
    rc = main([*argv, "--format", "json", *args])
    (report,) = json.loads(capsys.readouterr().out).values()
    return rc, report[provider]


@pytest.mark.parametrize(("schema", "exit_code"), [(_GOOD, 0), (_BAD, 1)])
def test_without_a_key_nothing_is_confirmed(tmp_path, capsys, schema, exit_code):
    rc, entry = _lint(tmp_path, capsys, schema)
    assert rc == exit_code  # the static errors decide
    assert entry["confirmed_by_provider"] is None
    assert all(f["confirmed_by_provider"] is None for f in entry["findings"])
    assert {f["kind"] for f in entry["findings"]}.isdisjoint({"drift", "live-rejection"})
    assert entry["live_verify"] == {
        "client": "mock",
        "verdict": "not_sent",
        "detail": "no request was sent to anthropic: ANTHROPIC_API_KEY is not set",
    }


def test_get_client_is_mock_without_key_real_with_key(monkeypatch):
    assert isinstance(get_client("openai"), MockProviderClient)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    client = get_client("openai")
    assert isinstance(client, RealHTTPClient)
    # allow_real=False must force the mock even when a key is present
    assert isinstance(get_client("openai", allow_real=False), MockProviderClient)


def test_the_mock_gives_no_verdict_and_says_why():
    out = verify_providers(_BAD, list(PROVIDERS))
    assert {r.accepted for r in out.values()} == {None}
    assert {r.verdict for r in out.values()} == {"not_sent"}
    assert out["gemini"].detail == "no request was sent to gemini: GEMINI_API_KEY is not set"
    for provider in ("mistral", "cohere"):  # a key would not help here
        assert out[provider].detail == (
            f"no request was sent to {provider}: schemafit has no live client for {provider}"
        )


def test_a_key_that_is_switched_off_is_not_reported_as_missing(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    result = verify_providers(_GOOD, ["openai"], allow_real=False)["openai"]
    assert result.detail == "no request was sent to openai: real calls are switched off"


@pytest.mark.parametrize(("schema", "exit_code"), [(_GOOD, 0), (_BAD, 1)])
def test_without_a_key_the_terminal_says_that_nothing_was_sent(
    monkeypatch, tmp_path, capsys, schema, exit_code
):
    def _boom(*a, **k):  # any network call is a bug on the default path
        raise AssertionError("network call attempted on the mock path")

    monkeypatch.setattr(live.urllib.request, "urlopen", _boom)
    rc = main(["lint", _write(tmp_path, schema), "--provider", "openai", "--live-verify"])
    assert rc == exit_code
    assert (
        "[openai] LIVE-VERIFY confirmed_by_provider=None client=mock "
        "(no request was sent to openai: OPENAI_API_KEY is not set)"
    ) in capsys.readouterr().out


@pytest.mark.parametrize("strict", [False, True])
def test_a_static_warning_without_a_key_is_not_drift(tmp_path, capsys, strict):
    """The mock used to refuse regex anchors in Cohere's name. Cohere never said that."""
    schema = {**_GOOD, "properties": {"n": {"type": "string", "pattern": "^[a-z]+$"}}}
    args = ["--strict"] if strict else []
    rc, entry = _lint(tmp_path, capsys, schema, *args, provider="cohere")
    assert rc == (1 if strict else 0)  # as without --live-verify
    assert [f["rule_id"] for f in entry["findings"]] == ["cohere-pattern-anchors"]
    assert entry["confirmed_by_provider"] is None


# --- the real client, with a fake transport: no key, no network ----------------

def _fake_provider(monkeypatch, status, body, provider="anthropic"):
    """Answer every request to ``provider`` with ``status`` and record what was sent."""
    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "", None, io.BytesIO(body))
        response = io.BytesIO(body)
        response.status = status
        return response

    monkeypatch.setenv(live.PROVIDER_KEY_ENV[provider], "not-a-key")
    monkeypatch.delenv("SCHEMAFIT_ANTHROPIC_MODEL", raising=False)
    monkeypatch.setattr(live.urllib.request, "urlopen", urlopen)
    return sent


def test_anthropic_probe_sends_a_strict_tool(monkeypatch):
    """The rules describe strict tools. Without ``strict`` the API checks none of them."""
    sent = _fake_provider(monkeypatch, 200, b"{}")
    result = verify_providers(_GOOD, ["anthropic"])["anthropic"]
    assert (result.accepted, result.client) == (True, "anthropic")
    assert [request.full_url for request in sent] == ["https://api.anthropic.com/v1/messages"]
    payload = json.loads(sent[0].data)
    assert payload["tools"] == [
        {"name": "schemafit_probe", "strict": True, "input_schema": _GOOD}
    ]
    assert sent[0].get_header("Anthropic-version") == "2026-10-21"
    # The earlier default, Claude Haiku 3.5, is retired: every request to it fails.
    assert payload["model"] == "claude-haiku-5-5"


def test_anthropic_probe_uses_the_model_from_the_environment(monkeypatch):
    sent = _fake_provider(monkeypatch, 200, b"{}")
    monkeypatch.setenv("SCHEMAFIT_ANTHROPIC_MODEL", "some-other-model")
    verify_providers(_GOOD, ["anthropic"])
    assert json.loads(sent[0].data)["model"] == "some-other-model"


def test_a_provider_that_accepts_the_schema_confirms_it(monkeypatch, tmp_path, capsys):
    _fake_provider(monkeypatch, 200, b"{}")
    rc, entry = _lint(tmp_path, capsys, _GOOD)
    assert (rc, entry["confirmed_by_provider"], entry["findings"]) == (0, True, [])
    assert entry["live_verify"] == {
        "client": "anthropic", "verdict": "accepted", "detail": "HTTP 200"
    }


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 529])
def test_an_answer_that_is_not_about_the_request_abstains(monkeypatch, tmp_path, capsys, status):
    body = json.dumps({"type": "error", "error": {"message": "why it failed"}}).encode()
    _fake_provider(monkeypatch, status, body)
    rc, entry = _lint(tmp_path, capsys, _GOOD)
    assert (rc, entry["confirmed_by_provider"], entry["findings"]) == (0, None, [])
    assert entry["live_verify"]["verdict"] == "abstained"
    assert entry["live_verify"]["detail"] == f"HTTP {status}"


def test_a_network_error_abstains(monkeypatch, tmp_path, capsys):
    def urlopen(request, timeout):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(live.urllib.request, "urlopen", urlopen)
    rc, entry = _lint(tmp_path, capsys, _GOOD)
    assert (rc, entry["confirmed_by_provider"], entry["findings"]) == (0, None, [])
    assert entry["live_verify"]["verdict"] == "abstained"


# --- a 400 is about the schema only if the answer says so -----------------------

_BAD_REQUEST = {"@type": "type.googleapis.com/google.rpc.BadRequest"}


def _google(*violations, reason=None, typed=_BAD_REQUEST):
    details = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    if violations:
        fields = [{"field": field, "description": "why"} for field in violations]
        details = [{**typed, "fieldViolations": fields}]
    error = {"code": 400, "status": "INVALID_ARGUMENT", "message": "why it failed"}
    return {"error": {**error, "details": details}}


def _openai(message="why it failed", **fields):
    return {"error": {"type": "invalid_request_error", "message": message, **fields}}


_SCHEMA_REFUSED = [
    ("openai", _openai(code="invalid_json_schema", param="response_format")),
    ("gemini", _google("generation_config.response_json_schema.properties[0].value")),
    ("gemini", _google("generationConfig.responseJsonSchema.items")),
    ("gemini", _google("contents", "generation_config.response_json_schema[0]")),
]


@pytest.mark.parametrize(("provider", "body"), _SCHEMA_REFUSED)
def test_a_400_that_names_the_schema_is_a_refusal(monkeypatch, tmp_path, capsys, provider, body):
    _fake_provider(monkeypatch, 400, json.dumps(body).encode(), provider)
    rc, entry = _lint(tmp_path, capsys, _GOOD, provider=provider)
    assert (rc, entry["confirmed_by_provider"]) == (1, False)
    assert entry["live_verify"]["verdict"] == "rejected"
    (finding,) = entry["findings"]
    assert (finding["rule_id"], finding["kind"]) == (f"{provider}-drift", "drift")
    assert finding["confirmed_by_provider"] is False
    assert "HTTP 400: why it failed" in finding["reason"]


def test_a_refusal_the_static_check_saw_coming_is_not_drift(monkeypatch, tmp_path, capsys):
    provider, body = _SCHEMA_REFUSED[0]
    _fake_provider(monkeypatch, 400, json.dumps(body).encode(), provider)
    rc, entry = _lint(tmp_path, capsys, _BAD, provider=provider)
    assert (rc, entry["confirmed_by_provider"]) == (1, False)
    assert all(f["confirmed_by_provider"] is False for f in entry["findings"])
    ids = [f["rule_id"] for f in entry["findings"]]
    assert "openai-live-rejection" in ids
    assert "openai-drift" not in ids


_REQUEST_ERRORS = [
    ("anthropic", _openai("Invalid max_tokens"), "Invalid max_tokens"),
    # Anthropic has no field or code for a refused schema and says not to match on the text.
    ("anthropic", _openai("tools.0.custom.input_schema: no"), "tools.0.custom.input_schema: no"),
    ("anthropic", _openai(code="invalid_json_schema"), "why it failed"),  # OpenAI's code
    ("openai", _openai(), "why it failed"),
    ("openai", _openai(code="unsupported_parameter", param="max_tokens"), "why it failed"),
    # A model without structured outputs refuses the parameter, whatever the schema is.
    ("openai", _openai(code=None, param="response_format"), "why it failed"),
    ("openai", _openai("code invalid_json_schema"), "code invalid_json_schema"),
    ("openai", _openai(code=["invalid_json_schema"]), "why it failed"),
    ("openai", {"error": "just text"}, "just text"),
    ("openai", {"message": "outside"}, "outside"),
    ("openai", {"error": {"message": 5}}, '{"error": {"message": 5}}'),
    ("gemini", _google(reason="API_KEY_INVALID"), "why it failed"),
    ("gemini", _google("generation_config"), "why it failed"),  # an unknown field in it
    # The field itself: also what a model without JSON Schema support could answer.
    ("gemini", _google("generation_config.response_json_schema"), "why it failed"),
    ("gemini", _google("generation_config.response_json_schema_x.y"), "why it failed"),
    ("gemini", _google("contents[0].parts"), "why it failed"),
    *(
        ("gemini", {"error": {"message": "m", "details": details}}, "m")
        for details in (
            [None, 5, {**_BAD_REQUEST, "fieldViolations": 5}],
            {**_BAD_REQUEST, "fieldViolations": [{}]},
            [{**_BAD_REQUEST, "fieldViolations": [5, {}]}],
        )
    ),
    # Only a detail that says it is a ``google.rpc.BadRequest`` has documented violations.
    *(
        ("gemini", _google("generationConfig.responseJsonSchema.x", typed=typed), "why it failed")
        for typed in (
            {},
            {"@type": None},
            {"@type": ["google.rpc.BadRequest"]},
            {"@type": "type.googleapis.com/google.rpc.ErrorInfo"},
            {"@type": "type.googleapis.com/google.rpc.BadRequest.FieldViolation"},
            {"@type": "type.googleapis.com/example.google.rpc.BadRequest"},
        )
    ),
]


def _assert_request_error(rc, entry, provider, message):
    assert (rc, entry["confirmed_by_provider"]) == (1, None)
    assert entry["live_verify"]["verdict"] == "request_error"
    assert entry["live_verify"]["detail"] == f"HTTP 400: {message}"
    (finding,) = entry["findings"]
    assert (finding["rule_id"], finding["kind"]) == (f"{provider}-request-error", "request-error")
    assert finding["confirmed_by_provider"] is None
    assert finding["reason"].endswith(f"HTTP 400: {message}")


@pytest.mark.parametrize(("provider", "body", "message"), _REQUEST_ERRORS)
def test_any_other_400_is_a_request_error(monkeypatch, tmp_path, capsys, provider, body, message):
    _fake_provider(monkeypatch, 400, json.dumps(body).encode(), provider)
    rc, entry = _lint(tmp_path, capsys, _GOOD, provider=provider)
    _assert_request_error(rc, entry, provider, message)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"", "the answer has no message"),
        (b" \n", "the answer has no message"),
        (b"<html>\n  Bad Request</html>", "<html> Bad Request</html>"),
        (b"\xff\xfe", "\ufffd\ufffd"),
        (b"null", "null"),
        (b"[]", "[]"),
        (b'"text"', '"text"'),
        pytest.param(b"x" * 500, "x" * 200, id="long"),
        pytest.param(b"[" * 100_000, "[" * 200, id="deep"),
    ],
)
@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_a_400_without_a_readable_error_is_a_request_error(
    monkeypatch, tmp_path, capsys, provider, body, message
):
    _fake_provider(monkeypatch, 400, body, provider)
    rc, entry = _lint(tmp_path, capsys, _GOOD, provider=provider)
    _assert_request_error(rc, entry, provider, message)


@pytest.mark.parametrize(
    "problem",
    [TimeoutError("timed out"), ConnectionResetError(), http.client.IncompleteRead(b"{")],
    ids=lambda problem: type(problem).__name__,
)
@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_a_400_stays_a_400_if_the_rest_of_the_answer_is_lost(
    monkeypatch, tmp_path, capsys, provider, problem
):
    class Lost(io.BytesIO):
        def read(self, *args):
            raise problem

    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 400, "", None, Lost())

    monkeypatch.setenv(live.PROVIDER_KEY_ENV[provider], "not-a-key")
    monkeypatch.setattr(live.urllib.request, "urlopen", urlopen)
    rc, entry = _lint(tmp_path, capsys, _GOOD, provider=provider)
    message = f"the answer could not be read ({type(problem).__name__})"
    _assert_request_error(rc, entry, provider, message)


def test_a_request_error_leaves_the_static_findings_alone(monkeypatch, tmp_path, capsys):
    _fake_provider(monkeypatch, 400, json.dumps(_openai("Invalid max_tokens")).encode())
    rc, entry = _lint(tmp_path, capsys, _BAD)
    assert rc == 1
    assert {f["confirmed_by_provider"] for f in entry["findings"]} == {None}
    ids = {f["rule_id"] for f in entry["findings"]}
    assert {"anthropic-additional-properties-false", "anthropic-request-error"} <= ids


def test_a_request_error_is_visible_in_the_terminal(monkeypatch, tmp_path, capsys):
    _fake_provider(monkeypatch, 400, json.dumps(_openai("Invalid max_tokens")).encode())
    rc = main(["lint", _write(tmp_path, _GOOD), "--provider", "anthropic", "--live-verify"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "(anthropic-request-error)" in out
    assert "confirmed_by_provider=None client=anthropic (HTTP 400: Invalid max_tokens)" in out
    assert "drift" not in out.lower()


@pytest.mark.parametrize(("files", "times"), [(1, 2), (2, 1)], ids=["provider", "file"])
def test_what_is_named_twice_is_asked_once(monkeypatch, tmp_path, capsys, files, times):
    """The second answer used to replace the first, so a refusal could end in exit code 0."""
    answers = iter([400, 200])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(RealHTTPClient, "_request", lambda *_args: (next(answers), "{}"))
    argv = ["lint", *[_write(tmp_path, _GOOD)] * files, "--live-verify"]
    rc = main([*argv, "--provider", ",".join(["anthropic"] * times)])
    out = capsys.readouterr().out
    assert rc == 1
    assert next(answers) == 200  # nobody asked for it
    assert out.startswith("[anthropic] FAIL: 1 error(s)")
    assert out.count("LIVE-VERIFY") == 1


def test_verify_providers_asks_each_provider_once(monkeypatch):
    sent = _fake_provider(monkeypatch, 200, b"{}")
    assert list(verify_providers(_GOOD, ["anthropic", "openai", "anthropic"])) == [
        "anthropic", "openai"
    ]
    assert len(sent) == 1


def test_each_schema_and_provider_keeps_its_own_verdict(monkeypatch, tmp_path, capsys):
    """One key is set: that provider answers, the others stay with the mock."""
    answers = iter([(200, {}), (400, _openai("Invalid max_tokens"))])

    def _answer(self, schema):
        status, body = next(answers)
        return status, json.dumps(body)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(RealHTTPClient, "_request", _answer)
    paths = [str(tmp_path / name) for name in ("a.json", "b.json")]
    for path in paths:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_GOOD, fh)
    argv = ["lint", *paths, "--provider", "openai,anthropic,cohere", "--live-verify"]
    rc = main([*argv, "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 1
    verdicts = {
        path.rsplit("/", 1)[1]: {p: entry["live_verify"]["verdict"] for p, entry in entries.items()}
        for path, entries in report.items()
    }
    assert verdicts == {
        "a.json": {"openai": "not_sent", "anthropic": "accepted", "cohere": "not_sent"},
        "b.json": {"openai": "not_sent", "anthropic": "request_error", "cohere": "not_sent"},
    }


# --- CLI integration, with an injected answer ------------------------------------

def test_cli_live_verify_fail_closed_even_when_static_passes(monkeypatch, tmp_path, capsys):
    # A schema that statically PASSES but the (injected) provider rejects must
    # still fail closed — the core value-add of a real live call.
    def _reject(schema, providers, **kwargs):
        return {
            p: LiveResult(p, accepted=False, client="openai", detail="injected") for p in providers
        }

    monkeypatch.setattr("schemafit.cli.verify_providers", _reject)
    rc = main(["lint", _write(tmp_path, _GOOD), "--provider", "openai", "--live-verify"])
    assert rc == 1
    assert "confirmed_by_provider=False" in capsys.readouterr().out


def test_cli_live_verify_abstain_does_not_fail(monkeypatch, tmp_path, capsys):
    # Abstain (None) is not a refutation: a clean schema with an abstaining live
    # call must still pass (no false CI failure).
    def _abstain(schema, providers, **kwargs):
        return {
            p: LiveResult(p, accepted=None, client="openai", detail="rate-limited")
            for p in providers
        }

    monkeypatch.setattr("schemafit.cli.verify_providers", _abstain)
    rc = main(["lint", _write(tmp_path, _GOOD), "--provider", "openai", "--live-verify"])
    assert rc == 0
    assert "confirmed_by_provider=None" in capsys.readouterr().out


def test_live_only_rejection_surfaces_in_json(monkeypatch, tmp_path, capsys):
    # A static-pass schema that the (injected) provider rejects must materialize a
    # first-class finding in JSON output — not just exit 1 with a PASS payload.
    def _reject(schema, providers, **kwargs):
        return {
            p: LiveResult(p, accepted=False, client="openai", detail="injected reject")
            for p in providers
        }

    monkeypatch.setattr("schemafit.cli.verify_providers", _reject)
    args = ["lint", _write(tmp_path, _GOOD), "--provider", "openai", "--live-verify"]
    rc = main([*args, "--format", "json"])
    out = capsys.readouterr().out
    assert rc == 1
    payload = json.loads(out)
    entry = next(iter(payload.values()))["openai"]
    assert entry["status"] == "FAIL"
    rule_ids = {f["rule_id"] for f in entry["findings"]}
    # v0.5: static-pass + live-reject is now surfaced as *-drift (rule-pack drift)
    assert "openai-drift" in rule_ids


def test_live_only_rejection_surfaces_in_sarif(monkeypatch, tmp_path, capsys):
    # The same static-pass / live-reject case must emit a non-empty SARIF run, or
    # GitHub code-scanning sees an empty results array and clears stale alerts.
    def _reject(schema, providers, **kwargs):
        return {
            p: LiveResult(p, accepted=False, client="openai", detail="injected reject")
            for p in providers
        }

    monkeypatch.setattr("schemafit.cli.verify_providers", _reject)
    rc = main(
        [
            "lint",
            _write(tmp_path, _GOOD),
            "--provider",
            "openai",
            "--live-verify",
            "--format",
            "sarif",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 1
    doc = json.loads(out)
    results = doc["runs"][0]["results"]
    assert results, "SARIF must not be empty when a live rejection fails CI"
    # v0.5: static-pass + live-reject surfaces as drift ruleId
    assert any(r["ruleId"] == "openai-drift" for r in results)


def test_live_abstain_does_not_synthesize_finding(monkeypatch, tmp_path, capsys):
    # Abstain (None) is not a rejection: no synthetic finding, clean pass.
    def _abstain(schema, providers, **kwargs):
        return {
            p: LiveResult(p, accepted=None, client="openai", detail="rate-limited")
            for p in providers
        }

    monkeypatch.setattr("schemafit.cli.verify_providers", _abstain)
    args = ["lint", _write(tmp_path, _GOOD), "--provider", "openai", "--live-verify"]
    rc = main([*args, "--format", "json"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    entry = next(iter(payload.values()))["openai"]
    assert entry["status"] == "PASS"
    assert not any(f["rule_id"] == "openai-live-rejection" for f in entry["findings"])


def test_no_live_verify_leaves_static_path_unchanged(tmp_path, capsys):
    # Without the flag: no LIVE-VERIFY output, unchanged exit codes.
    rc = main(["lint", _write(tmp_path, _BAD), "--provider", "anthropic"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "LIVE-VERIFY" not in out
    assert "confirmed_by_provider" not in out


# --- regression: --live-verify is opt-in; never auto-enabled by the runtime env -

def test_docker_stdin_without_flag_stays_static(monkeypatch, capsys):
    """`--live-verify` is opt-in by contract. A Dockerized bare `lint -` (no flag)
    must keep the static default: no implicit /.dockerenv probe may turn live
    verification on and change exit-code/output semantics for stdin consumers.
    """
    anchored = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"id": {"type": "string", "pattern": "^[a-z]+$"}},
        "required": ["id"],
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(anchored)))
    # Simulate running inside a container: /.dockerenv "exists".
    real_exists = os.path.exists
    monkeypatch.setattr(
        os.path, "exists", lambda p: True if p == "/.dockerenv" else real_exists(p)
    )
    rc = main(["lint", "-", "--provider", "cohere"])
    out = capsys.readouterr().out
    assert rc == 0, f"static-clean schema must pass without --live-verify; got {rc}: {out[:200]}"
    assert "LIVE-VERIFY" not in out
    assert "drift" not in out.lower()
    assert "confirmed_by_provider" not in out
