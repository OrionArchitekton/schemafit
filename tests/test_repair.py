"""Repair must turn a failing schema into a passing one (reproduce -> fix)."""

from __future__ import annotations

import json

import pytest

from schemafit import has_errors, lint, repair
from schemafit.cli import main


def test_repair_strips_anthropic_keywords_then_passes():
    # CORE FAILURE-MODE TEST: assert it fails first, then passes after repair.
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 50},
            "email": {"type": "string", "format": "email"},
            "age": {"type": "integer", "minimum": 0, "maximum": 120},
        },
        "required": ["name", "email", "age"],
    }
    assert has_errors(lint(schema, "anthropic"))  # fires pre-fix

    fixed, rep = repair(schema, "anthropic")
    assert not has_errors(lint(fixed, "anthropic"))  # clean post-fix
    assert rep["auto_fixed"], "expected auto-fixes recorded"
    assert rep["lossy"], "dropping validation constraints is lossy and must be flagged"
    # original is untouched (deepcopy)
    assert "minimum" in schema["properties"]["age"]
    assert "minimum" not in fixed["properties"]["age"]
    # keywords the provider accepts survive the repair
    assert fixed["properties"]["name"] == schema["properties"]["name"]
    assert fixed["properties"]["email"] == schema["properties"]["email"]


def test_repair_injects_additional_properties_false():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    assert has_errors(lint(schema, "openai"))
    fixed, _rep = repair(schema, "openai")
    assert fixed["additionalProperties"] is False
    assert not has_errors(lint(fixed, "openai"))


def test_repair_fills_required():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
        "required": ["a"],
    }
    fixed, rep = repair(schema, "openai")
    assert set(fixed["required"]) == {"a", "b"}
    assert rep["lossy"], "making optional fields required is lossy and must be flagged"
    assert not has_errors(lint(fixed, "openai"))


def test_repair_flags_unfixable_as_manual():
    # OpenAI oneOf-inside-array-items (an error-severity rule) cannot be safely
    # auto-rewritten -> it must be surfaced as manual_required, not silently fixed.
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"xs": {"type": "array", "items": {"oneOf": [{"type": "string"}]}}},
        "required": ["xs"],
    }
    _fixed, rep = repair(schema, "openai")
    assert rep["manual_required"], "oneOf-in-array-items must be surfaced as manual"


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize(("provider", "rule"), [
    ("openai", "openai-root-must-be-object"), ("cohere", "cohere-root-must-be-object"),
])
def test_repair_reports_true_and_false_as_the_whole_schema(tmp_path, capsys, whole, provider, rule):
    assert [f.rule_id for f in lint(whole, provider)] == [rule]
    fixed, report = repair(whole, provider)
    assert fixed is whole
    assert report["manual_required"] == [f"{rule} @ #"]
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(whole), encoding="utf-8")
    assert main(["repair", str(path), "--provider", provider]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) is whole
    assert err == (
        "repair: auto_fixed=0 lossy=0 manual_required=1\n"
        f"  MANUAL {rule} @ #: there is no automatic fix for this rule. Next: put this schema in "
        "a property of a root object, then run repair again\n"
    )


def test_repair_keeps_the_input_key_order(tmp_path, capsys):
    # Both OpenAI and Anthropic write properties in the order the schema lists them.
    schema = {
        "type": "object",
        "properties": {"zeta": {"type": "string"}, "alpha": {"type": "string"}},
        "required": ["zeta", "alpha"],
        "additionalProperties": False,
    }
    source = tmp_path / "in.json"
    source.write_text(json.dumps(schema))
    out = tmp_path / "out.json"

    assert main(["repair", str(source), "--provider", "openai"]) == 0
    assert capsys.readouterr().out == json.dumps(schema, indent=2) + "\n"
    assert main(["repair", str(source), "--provider", "openai", "--out", str(out)]) == 0
    assert out.read_text() == json.dumps(schema, indent=2) + "\n"


def test_repair_appends_missing_required_names_in_property_order():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {name: {"type": "string"} for name in ("z", "m", "a", "k")},
        "required": ["m"],
    }
    assert repair(schema, "openai")[0]["required"] == ["m", "z", "a", "k"]


@pytest.mark.parametrize(
    ("listed", "expected"),
    [(["a", "a"], ["a", "b", "c"]), (["c", "a"], ["c", "a", "b"])],
)
def test_repair_lists_each_required_name_once_and_keeps_the_listed_order(listed, expected):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {name: {"type": "string"} for name in ("a", "b", "c")},
        "required": listed,
    }
    assert repair(schema, "openai")[0]["required"] == expected


def _open(name: str) -> dict:
    """An open object that requires one property."""
    return {"type": "object", "properties": {name: {"type": "string"}}, "required": [name]}


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize(
    "schema",
    [
        {"allOf": [_open("a"), _open("b")]},
        {**_open("b"), "allOf": [{"$ref": "#/$defs/Base"}], "$defs": {"Base": _open("a")}},
        {**_open("b"), "anyOf": [_open("a"), {"type": "null"}]},
        {**_open("b"), "$ref": "#/$defs/Base", "$defs": {"Base": _open("a")}},
        {**_open("b"), "if": _open("a"), "then": _open("a"), "else": _open("a")},
        {**_open("b"), "dependentSchemas": {"b": _open("a")}},
        {**_open("b"), "not": _open("a")},
        # The same property is described twice, one level down.
        {"allOf": [{"properties": {"x": _open("a")}}, {"properties": {"x": _open("b")}}]},
        # The second schema is reached through two references.
        {
            **_open("b"),
            "allOf": [{"$ref": "#/$defs/One"}],
            "$defs": {"One": {"$ref": "#/$defs/Two"}, "Two": _open("a")},
        },
        {"type": "array", "items": _open("a"), "contains": _open("b")},
        # A single-member allOf, but its member is not alone.
        {**_open("b"), "allOf": [_open("a")]},
        {"allOf": [{"allOf": [_open("a"), _open("b")]}], "description": "where"},
    ],
)
def test_repair_does_not_close_objects_that_share_a_value(schema, provider):
    # Closing both sides would leave a schema that nothing can satisfy.
    fixed, report = repair(schema, provider)
    assert '"additionalProperties"' not in json.dumps(fixed)
    assert any("additional-properties-false" in tag for tag in report["manual_required"])


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("beside", [{}, {"title": "T", "default": None}, {"nullable": True}])
def test_repair_still_closes_a_plain_union_or_reference(beside, provider):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "x": {"anyOf": [_open("a"), {"type": "null"}], **beside},
            "y": {"$ref": "#/$defs/Y", **beside},
        },
        "required": ["x", "y"],
        "$defs": {"Y": _open("b")},
    }
    fixed, report = repair(schema, provider)
    assert fixed["properties"]["x"]["anyOf"][0]["additionalProperties"] is False
    assert fixed["$defs"]["Y"]["additionalProperties"] is False
    assert report["manual_required"] == []
    assert not has_errors(lint(fixed, provider))


@pytest.mark.parametrize("keyword", ["not", "if"])
@pytest.mark.parametrize(
    ("inner", "defs", "provider"),
    [
        ({"minimum": 5}, {}, "anthropic"),  # strip
        ({"type": "object"}, {}, "anthropic"),  # set_false
        ({"type": "object", "properties": {"a": {}}}, {}, "openai"),  # fill_required
        ({"properties": {"n": {"minimum": 5}}}, {}, "anthropic"),  # deeper down
        ({"$ref": "#/$defs/N"}, {"N": {"minimum": 5}}, "anthropic"),  # by reference
    ],
)
def test_repair_edits_nothing_under_not_or_if(keyword, inner, defs, provider):
    # Loosening a schema there tightens the whole: {"not": {}} rejects everything.
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"x": {keyword: inner}},
        "required": ["x"],
        "$defs": defs,
    }
    fixed, report = repair(schema, provider)
    assert fixed == schema
    assert report["manual_required"] and not report["auto_fixed"]


def test_repair_closes_the_target_of_a_single_member_allof():
    # Older Pydantic versions write a described reference this way.
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "home": {"allOf": [{"$ref": "#/$defs/Address"}], "description": "where"}
        },
        "required": ["home"],
        "$defs": {"Address": _open("street")},
    }
    fixed, report = repair(schema, "anthropic")
    assert fixed["$defs"]["Address"]["additionalProperties"] is False
    assert report["manual_required"] == []
    assert lint(fixed, "anthropic") == []
