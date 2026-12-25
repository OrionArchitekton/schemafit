"""CLI exit codes and output contracts (what CI depends on)."""

from __future__ import annotations

import io
import json

import pytest

from schemafit.cli import main


def _write(tmp_path, obj):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


def test_lint_exit_1_on_violation(tmp_path, capsys):
    path = _write(
        tmp_path, {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}
    )
    rc = main(["lint", path, "--provider", "anthropic"])
    assert rc == 1
    assert "FAIL" in capsys.readouterr().out


def test_lint_exit_0_on_clean(tmp_path, capsys):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"n": {"type": "string"}},
        "required": ["n"],
    }
    path = _write(tmp_path, schema)
    rc = main(["lint", path, "--provider", "openai,anthropic,gemini"])
    assert rc == 0
    assert "PASS" in capsys.readouterr().out


def test_lint_json_format_is_valid_json(tmp_path, capsys):
    path = _write(tmp_path, {"type": "object", "properties": {"n": {"minLength": 1}}})
    rc = main(["lint", path, "--provider", "anthropic", "--format", "json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload[path]["anthropic"]["status"] == "FAIL"
    assert payload[path]["anthropic"]["findings"]


def test_lint_multiple_files(tmp_path):
    good = _write(
        tmp_path,
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"n": {"type": "string"}},
            "required": ["n"],
        },
    )
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "object", "properties": {"n": {"minLength": 1}}}))
    rc = main(["lint", good, str(bad), "--provider", "anthropic"])
    assert rc == 1  # one bad file fails the whole run


def test_strict_flag_fails_on_warning(tmp_path, capsys):
    # A recursive $ref is a Gemini warning; default lint passes, --strict fails.
    path = _write(tmp_path, {"type": "object", "properties": {"s": {"$ref": "#"}}})
    assert main(["lint", path, "--provider", "gemini"]) == 0
    capsys.readouterr()
    assert main(["lint", path, "--provider", "gemini", "--strict"]) == 1


def test_repair_command_writes_valid_output(tmp_path, capsys):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"age": {"type": "integer", "minimum": 1}},
        "required": ["age"],
    }
    path = _write(tmp_path, schema)
    out = tmp_path / "fixed.json"
    rc = main(["repair", path, "--provider", "anthropic", "--out", str(out)])
    assert rc == 0
    fixed = json.loads(out.read_text())
    assert "minimum" not in fixed["properties"]["age"]


def test_repair_says_why_it_left_something(tmp_path, capsys):
    path = _write(tmp_path, {"type": "object", "minProperties": 1})
    assert main(["repair", path, "--provider", "openai"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"type": "object", "minProperties": 1}
    assert captured.err.splitlines()[-1] == (
        "  MANUAL openai-additional-properties-false @ #: "
        "'minProperties' is 1, and only 0 of the listed properties can be shown to have a value. "
        "Next: list more properties or lower 'minProperties', then run repair again"
    )


def test_repair_says_what_each_change_costs(tmp_path, capsys):
    schema = {"type": "object", "additionalProperties": False, "properties": {"a": {}}}
    assert main(["repair", _write(tmp_path, schema), "--provider", "openai"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {**schema, "required": ["a"]}
    assert captured.err.splitlines() == [
        "repair: auto_fixed=1 lossy=1 manual_required=0",
        "  LOSSY openai-all-properties-required @ #/properties/a: "
        "a value that leaves out 'a' no longer fits",
    ]


def test_providers_command(capsys):
    assert main(["providers"]) == 0
    assert "anthropic" in capsys.readouterr().out


def test_providers_matrix_is_exactly_five(capsys):
    # v0.3 adds the Mistral + Cohere rule packs, taking the provider matrix 3->5.
    # Locks the cut against scope creep (Bedrock/Vertex/JS-port stay deferred).
    assert main(["providers"]) == 0
    assert capsys.readouterr().out.split() == [
        "openai",
        "anthropic",
        "gemini",
        "mistral",
        "cohere",
    ]


def test_json_format_carries_confirmed_field_backward_compatible(tmp_path, capsys):
    # The new Finding.confirmed_by_provider serializes as null on the static path.
    path = _write(tmp_path, {"type": "object", "properties": {"n": {"minLength": 1}}})
    assert main(["lint", path, "--provider", "anthropic", "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    findings = payload[path]["anthropic"]["findings"]
    assert findings and all(f["confirmed_by_provider"] is None for f in findings)


def test_demo_command_proof(capsys):
    rc = main(["demo"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "PROOF_OK" in out
    assert "MULTI:" in out
    # The demo asks no provider, so it must not speak for one.
    assert "rejected" not in out
    assert "breaks a published anthropic rule" in out


def _standard_input(data: bytes, encoding: str) -> io.TextIOWrapper:
    """As Python sets it up in a C locale, where it lets broken UTF-8 through."""
    return io.TextIOWrapper(io.BytesIO(data), encoding=encoding, errors="surrogateescape")


@pytest.mark.parametrize("command", ["lint", "repair"])
@pytest.mark.parametrize("encoding", ["latin-1", "utf-16"])
def test_input_that_is_not_utf_8_exits_2(monkeypatch, tmp_path, capsys, command, encoding):
    """Exit code 1 would say that the schema has an error."""
    data = '{"type": "object", "description": "caf\u00e9"}'.encode(encoding)
    path = tmp_path / "schema.json"
    path.write_bytes(data)
    monkeypatch.setattr("sys.stdin", _standard_input(data, "utf-8"))
    for name in (str(path), "-"):
        assert main([command, name, "--provider", "openai"]) == 2
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith(f"error: cannot read schema {name!r}: not UTF-8 text: ")
        assert len(err.splitlines()) == 1


def test_standard_input_is_utf_8_whatever_the_locale(monkeypatch, capsys):
    data = '{"type": "string", "description": "caf\u00e9"}'.encode()
    monkeypatch.setattr("sys.stdin", _standard_input(data, "cp1252"))
    assert main(["repair", "-", "--provider", "gemini"]) == 0
    assert json.loads(capsys.readouterr().out)["description"] == "caf\u00e9"


@pytest.mark.parametrize(
    ("encoding", "shown"), [("ascii", b"caf\\xe9\\ud800"), ("utf-8", b"caf\xc3\xa9\\ud800")]
)
def test_lint_escapes_what_the_terminal_cannot_show(monkeypatch, tmp_path, encoding, shown):
    """A warning must not end in a traceback and exit code 1."""
    path = _write(tmp_path, {"properties": {"caf\u00e9\ud800": {"minLength": 1}}})
    out = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    monkeypatch.setattr("sys.stdout", out)
    assert main(["lint", path, "--provider", "gemini"]) == 0
    out.flush()
    assert b"#/properties/" + shown in out.buffer.getvalue()


def test_deeply_nested_schema_exits_2_not_traceback(tmp_path):
    # A hostile/malformed deeply-nested schema must exit cleanly (2), never crash
    # with an uncaught RecursionError that masquerades as a lint failure (1).
    depth = 5000
    text = '{"not":' * depth + '{"type":"object"}' + "}" * depth
    path = tmp_path / "deep.json"
    path.write_text(text, encoding="utf-8")
    rc = main(["lint", str(path), "--provider", "anthropic"])
    assert rc == 2


def test_human_output_and_help_use_no_long_dashes(tmp_path, capsys):
    # The human report and --help text get pasted into READMEs and launch posts,
    # so they stick to ASCII punctuation (no em/en dashes).
    path = _write(
        tmp_path, {"type": "object", "properties": {"n": {"type": "string", "minLength": 1}}}
    )
    main(["lint", path, "--provider", "openai,anthropic"])
    out = capsys.readouterr().out
    assert "[anthropic] FAIL: " in out
    try:
        main(["lint", "--help"])
    except SystemExit:
        pass
    out += capsys.readouterr().out
    long_dashes = {chr(0x2014), chr(0x2013), chr(0x2015)}  # em, en, horizontal bar
    assert not long_dashes & set(out)
