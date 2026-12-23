"""Each rule must match what the provider's own docs say.

One section per provider. Every case names the documented behavior it pins, so a
rule that drifts from the docs fails here rather than in a user's CI.
"""

from __future__ import annotations

import pytest

from schemafit import lint, live, repair
from schemafit.linter import PROVIDERS, load_rule_pack


def _obj(**props) -> dict:
    """A strict-shaped object, so only the property under test can produce findings."""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": props,
        "required": list(props),
    }


def _sev(schema: object, provider: str) -> dict[str, str]:
    """``{rule_id: severity}`` for every finding."""
    return {f.rule_id: f.severity for f in lint(schema, provider)}


# --- Anthropic: platform.claude.com .../structured-outputs/schema-rules ---------


@pytest.mark.parametrize("keyword", ["minLength", "maxLength"])
def test_anthropic_length_keywords_are_accepted_but_not_enforced(keyword):
    # "The API accepts minLength and maxLength but doesn't enforce them"
    schema = _obj(s={"type": "string", keyword: 3})
    assert _sev(schema, "anthropic") == {f"anthropic-no-{keyword}": "warning"}
    fixed, report = repair(schema, "anthropic")
    assert fixed == schema, "repair must not delete a keyword the API accepts"
    assert report["auto_fixed"] == []


@pytest.mark.parametrize("value", [0, 1])
def test_anthropic_accepts_min_items_zero_and_one(value):
    # "Array minItems (only values 0 and 1 supported)"
    schema = _obj(xs={"type": "array", "items": {"type": "string"}, "minItems": value})
    assert _sev(schema, "anthropic") == {}
    assert repair(schema, "anthropic")[0] == schema


@pytest.mark.parametrize("value", [2, 10, True])
def test_anthropic_rejects_any_other_min_items(value):
    # True is not the integer 1, although Python compares them equal.
    schema = _obj(xs={"type": "array", "items": {"type": "string"}, "minItems": value})
    findings = lint(schema, "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [("anthropic-no-minItems", "error")]
    assert findings[0].json_pointer == "#/properties/xs/minItems"


@pytest.mark.parametrize(
    "value",
    ["date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"],
)
def test_anthropic_accepts_documented_formats(value):
    schema = _obj(s={"type": "string", "format": value})
    assert _sev(schema, "anthropic") == {}
    assert repair(schema, "anthropic")[0] == schema


def test_anthropic_rejects_formats_outside_the_list():
    # The SDK docs warn that an unsupported format value can "cause a remote error".
    schema = _obj(s={"type": "string", "format": "iri"})
    assert _sev(schema, "anthropic") == {"anthropic-no-format": "error"}
    fixed, report = repair(schema, "anthropic")
    assert "format" not in fixed["properties"]["s"]
    assert report["lossy"], "dropping a format is lossy and must be flagged"


@pytest.mark.parametrize(
    "pattern",
    [
        "^[A-Z]{3}-[0-9]{4}$",
        "[a-z]+",
        "(foo|bar)?",
        r"\d+\.\d+",
        r"[\b]",  # inside a class, \b is a backspace character
        r"\\1",  # an escaped backslash, then the digit 1
        r"\\b",
        "[(?=]",  # literal characters inside a class
        "(?:abc)+",
    ],
)
def test_anthropic_accepts_supported_patterns(pattern):
    schema = _obj(s={"type": "string", "pattern": pattern})
    assert _sev(schema, "anthropic") == {}
    assert repair(schema, "anthropic")[0] == schema, "repair must keep a supported pattern"


@pytest.mark.parametrize(
    "pattern",
    [
        r"(a)\1",
        r"(?<q>a)\k<q>",
        "(?=foo)bar",
        "(?!foo)bar",
        "(?<=a)b",
        "(?<!a)b",
        r"\bword\b",
        r"a\B",
    ],
)
def test_anthropic_rejects_unsupported_regex_features(pattern):
    # Docs: backreferences, lookaheads and lookbehinds, and word boundaries.
    schema = _obj(s={"type": "string", "pattern": pattern})
    assert _sev(schema, "anthropic") == {"anthropic-no-pattern": "error"}


def test_a_non_string_pattern_does_not_crash_the_linter():
    assert _sev(_obj(s={"type": "string", "pattern": 5}), "anthropic") == {}


@pytest.mark.parametrize(
    "extra", [{}, {"additionalProperties": True}, {"additionalProperties": {"type": "string"}}]
)
def test_anthropic_requires_additional_properties_false_on_every_object(extra):
    # "additionalProperties (must be set to false for objects)"
    schema = _obj(o={"type": "object", "properties": {}, **extra})
    findings = lint(schema, "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [
        ("anthropic-additional-properties-false", "error")
    ]
    fixed, _report = repair(schema, "anthropic")
    assert fixed["properties"]["o"]["additionalProperties"] is False
    assert lint(fixed, "anthropic") == []
    # The docs state the requirement, not what the API does when the key is left out.
    assert "do not say what happens when it is left out" in findings[0].reason


@pytest.mark.parametrize(
    "keyword", ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"]
)
def test_anthropic_rejects_numerical_constraints(keyword):
    # "Numerical constraints (such as minimum, maximum, multipleOf)" return a 400.
    schema = _obj(n={"type": "integer", keyword: 2})
    assert _sev(schema, "anthropic") == {f"anthropic-no-{keyword}": "error"}


@pytest.mark.parametrize(("keyword", "value"), [("maxItems", 3), ("uniqueItems", True)])
def test_anthropic_rejects_other_array_constraints(keyword, value):
    # "Array constraints beyond minItems of 0 or 1" return a 400.
    schema = _obj(xs={"type": "array", "items": {"type": "string"}, keyword: value})
    assert _sev(schema, "anthropic") == {f"anthropic-no-{keyword}": "error"}


@pytest.mark.parametrize("keyword", ["minProperties", "maxProperties"])
def test_anthropic_property_counts_are_unsourced_so_only_warn(keyword):
    # The docs do not mention these. A rule with no source must not fail CI.
    schema = {**_obj(s={"type": "string"}), keyword: 1}
    findings = lint(schema, "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [(f"anthropic-no-{keyword}", "warning")]
    assert "docs do not mention" in findings[0].reason
    assert repair(schema, "anthropic")[0] == schema


@pytest.mark.parametrize(
    ("rule_id", "node"),
    [
        ("anthropic-no-oneOf", {"oneOf": [{"type": "string"}, {"type": "integer"}]}),
        ("anthropic-no-not", {"type": "string", "not": {"const": "x"}}),
    ],
)
def test_anthropic_rejects_one_of_and_not(rule_id, node):
    schema = _obj(x=node)
    assert _sev(schema, "anthropic") == {rule_id: "error"}
    fixed, report = repair(schema, "anthropic")
    assert fixed == schema
    assert report["manual_required"], "a composition rewrite must be left to a person"


def test_anthropic_nullable_warns_because_only_later_models_reject_it():
    schema = _obj(s={"type": "string", "nullable": True})
    assert _sev(schema, "anthropic") == {"anthropic-no-nullable": "warning"}


_UNION = [{"type": "string"}, {"type": "null"}]


@pytest.mark.parametrize(
    "node",
    [
        {"anyOf": _UNION},
        {"anyOf": _UNION, "title": "T", "description": "D", "default": None},
    ],
)
def test_anthropic_accepts_any_of_with_annotations(node):
    assert _sev(_obj(x=node), "anthropic") == {}


def test_anthropic_rejects_any_of_beside_type_or_properties():
    # "anyOf in the same schema object as keywords such as type or properties"
    findings = lint(_obj(x={"type": "string", "anyOf": _UNION}), "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [("anthropic-anyof-siblings", "error")]
    assert findings[0].json_pointer == "#/properties/x/anyOf"
    root = {**_obj(a={"type": "string"}), "anyOf": [{"type": "object"}]}
    assert "anthropic-anyof-siblings" in _sev(root, "anthropic")


@pytest.mark.parametrize(
    ("keyword", "value"),
    [
        ("required", ["a"]),
        ("additionalProperties", False),
        ("items", {"type": "string"}),
        ("enum", ["a"]),
        ("const", "a"),
    ],
)
def test_anthropic_any_of_beside_other_keywords_is_inferred_so_only_warns(keyword, value):
    # The docs name `type` and `properties` as examples. The rest is our reading of them.
    findings = lint(_obj(x={"anyOf": _UNION, keyword: value}), "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [
        ("anthropic-anyof-other-siblings", "warning")
    ]
    assert "Inferred" in findings[0].reason


@pytest.mark.parametrize(
    "node",
    [{"enum": ["a", 1, 1.5, True, None]}, {"const": "a"}, {"const": None}],
)
def test_anthropic_accepts_scalar_enum_and_const(node):
    assert _sev(_obj(x=node), "anthropic") == {}


@pytest.mark.parametrize(
    ("rule_id", "node"),
    [
        ("anthropic-enum-scalars-only", {"enum": ["a", {"b": 1}]}),
        ("anthropic-enum-scalars-only", {"enum": [["a"]]}),
        ("anthropic-const-scalars-only", {"const": {"a": 1}}),
        ("anthropic-const-scalars-only", {"const": ["a"]}),
    ],
)
def test_anthropic_rejects_objects_and_arrays_in_enum_and_const(rule_id, node):
    assert _sev(_obj(x=node), "anthropic") == {rule_id: "error"}


@pytest.mark.parametrize("ref", ["https://example.com/s.json", "other.json#/$defs/A"])
def test_anthropic_rejects_external_refs(ref):
    assert _sev(_obj(x={"$ref": ref}), "anthropic") == {"anthropic-no-external-ref": "error"}


def test_anthropic_accepts_local_refs():
    schema = {**_obj(x={"$ref": "#/$defs/A"}, y={"$ref": "#/$defs/A"}), "$defs": {"A": _obj()}}
    assert _sev(schema, "anthropic") == {}


def test_anthropic_accepts_a_chain_of_refs_that_never_loops():
    schema = {
        **_obj(x={"$ref": "#/$defs/A"}),
        "$defs": {"A": _obj(b={"$ref": "#/$defs/B"}), "B": _obj(s={"type": "string"})},
    }
    assert _sev(schema, "anthropic") == {}


@pytest.mark.parametrize("defs", ["$defs", "definitions"])
def test_anthropic_rejects_recursion_through_defs(defs):
    # Direct (Node -> Node) and indirect (A -> B -> A) loops.
    direct = {
        **_obj(root={"$ref": f"#/{defs}/Node"}),
        defs: {"Node": _obj(next={"anyOf": [{"$ref": f"#/{defs}/Node"}, {"type": "null"}]})},
    }
    findings = lint(direct, "anthropic")
    # Only the reference that closes the loop is reported, not every use of Node.
    assert [(f.rule_id, f.severity, f.json_pointer) for f in findings] == [
        (
            "anthropic-no-recursive-defs",
            "error",
            f"#/{defs}/Node/properties/next/anyOf/0/$ref",
        )
    ]
    indirect = {
        **_obj(root={"$ref": f"#/{defs}/A"}),
        defs: {"A": _obj(b={"$ref": f"#/{defs}/B"}), "B": _obj(a={"$ref": f"#/{defs}/A"})},
    }
    assert [f.rule_id for f in lint(indirect, "anthropic")] == ["anthropic-no-recursive-defs"] * 2


def test_anthropic_root_self_reference_only_warns():
    # Accepted, but Claude 5.5 and earlier can return an empty or invalid value for it.
    schema = _obj(child={"anyOf": [{"$ref": "#"}, {"type": "null"}]})
    assert _sev(schema, "anthropic") == {"anthropic-root-recursion": "warning"}


def test_anthropic_other_loops_outside_defs_are_called_undocumented():
    # The docs accept only a reference to the whole schema ("#") outside $defs.
    schema = _obj(a=_obj(child={"$ref": "#/properties/a"}))
    findings = lint(schema, "anthropic")
    assert [(f.rule_id, f.severity) for f in findings] == [("anthropic-root-recursion", "warning")]
    assert "not documented" in findings[0].reason


def test_a_property_named_definitions_is_not_a_definitions_block():
    schema = _obj(definitions=_obj(child={"$ref": "#"}))
    assert _sev(schema, "anthropic") == {"anthropic-root-recursion": "warning"}


def test_escaped_ref_tokens_still_resolve():
    schema = {
        **_obj(x={"$ref": "#/$defs/a~1b%20c"}),
        "$defs": {"a/b c": _obj(me={"$ref": "#/$defs/a~1b%20c"})},
    }
    assert _sev(schema, "anthropic") == {"anthropic-no-recursive-defs": "error"}


def test_anthropic_all_of_limits():
    leaf = {"type": "string"}
    # One member, or several plain members of the same type, are fine.
    one_member = {**_obj(x={"allOf": [{"$ref": "#/$defs/A"}]}), "$defs": {"A": leaf}}
    assert _sev(one_member, "anthropic") == {}
    assert _sev(_obj(x={"allOf": [leaf, {"description": "d"}]}), "anthropic") == {}
    # "allOf with two or more schemas when one of them directly contains $ref, anyOf, or allOf"
    for member in ({"$ref": "#/$defs/A"}, {"anyOf": _UNION}, {"allOf": [leaf]}):
        schema = {**_obj(x={"allOf": [member, {"description": "d"}]}), "$defs": {"A": leaf}}
        assert _sev(schema, "anthropic") == {"anthropic-allof-nested-composition": "error"}, member
    # "allOf with schemas that conflict (e.g. different type values)"
    clash = _obj(x={"allOf": [{"type": "string"}, {"type": "integer"}]})
    assert _sev(clash, "anthropic") == {"anthropic-allof-type-conflict": "error"}
    overlap = _obj(x={"allOf": [{"type": ["string", "null"]}, {"type": "string"}]})
    assert _sev(overlap, "anthropic") == {}


# --- OpenAI: developers.openai.com/api/docs/guides/structured-outputs -----------


def test_openai_default_is_not_documented_as_rejected_so_only_warns():
    # The guide says nothing about `default`, and reports of the API's behavior conflict.
    schema = _obj(s={"type": "string", "default": "x"})
    assert _sev(schema, "openai") == {"openai-no-default": "warning"}
    assert repair(schema, "openai")[0] == schema, "repair must not delete an accepted keyword"


def test_openai_rejects_one_of_everywhere_and_reports_it_once():
    union = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
    assert _sev(_obj(x=union), "openai") == {"openai-no-oneof": "error"}
    in_items = lint(_obj(xs={"type": "array", "items": union}), "openai")
    assert [f.rule_id for f in in_items] == ["openai-no-oneof-in-array-items"]


@pytest.mark.parametrize(
    ("keyword", "value"),
    [
        ("allOf", [{"type": "string"}]),
        ("not", {"const": "x"}),
        ("dependentRequired", {"a": ["b"]}),
        ("dependentSchemas", {"a": {"type": "string"}}),
        ("if", {"type": "string"}),
        ("then", {"type": "string"}),
        ("else", {"type": "string"}),
    ],
)
def test_openai_rejects_the_unsupported_composition_keywords(keyword, value):
    schema = _obj(x={"type": "string", keyword: value})
    assert _sev(schema, "openai") == {f"openai-no-{keyword}": "error"}


@pytest.mark.parametrize(
    "root",
    [
        {"type": "array", "items": {"type": "string"}},
        {"type": "string"},
        {"enum": ["a"]},
    ],
)
def test_openai_root_must_be_an_object(root):
    assert _sev(root, "openai") == {"openai-root-must-be-object": "error"}


def test_openai_root_must_not_be_any_of():
    schema = {**_obj(a={"type": "string"}), "anyOf": [_obj(), _obj()]}
    assert _sev(schema, "openai") == {"openai-root-no-anyof": "error"}
    # anyOf below the root is supported.
    assert _sev(_obj(a={"anyOf": _UNION}), "openai") == {}


@pytest.mark.parametrize(
    "target", [{"type": "string"}, {"anyOf": _UNION}, {"$ref": "#/$defs/B"}]
)
def test_openai_root_ref_must_lead_to_an_object(target):
    schema = {"$ref": "#/$defs/A", "$defs": {"A": target, "B": {"type": "string"}}}
    assert _sev(schema, "openai") == {"openai-root-must-be-object": "error"}


def test_openai_root_type_is_judged_before_its_ref():
    defs = {"$defs": {"Obj": _obj(), "Str": {"type": "string"}}}
    typed = {"type": "object", "$ref": "#/$defs/Str", "additionalProperties": False, **defs}
    assert _sev(typed, "openai") == {}
    findings = lint({"type": "string", "$ref": "#/$defs/Obj", **defs}, "openai")
    assert [f.json_pointer for f in findings] == ["#/type"]


@pytest.mark.parametrize("provider", ["openai", "cohere"])
def test_a_boolean_root_is_not_an_object(provider):
    assert _sev(True, provider) == {f"{provider}-root-must-be-object": "error"}


def test_openai_root_ref_to_an_object_or_to_nowhere_is_not_flagged():
    # The guide does not say whether a root $ref is allowed, so only its target is judged.
    schema = {"$ref": "#/$defs/A", "$defs": {"A": _obj(s={"type": "string"})}}
    assert _sev(schema, "openai") == {}
    for ref in ("#/$defs/Missing", "#", "https://example.com/s.json"):
        assert _sev({"$ref": ref}, "openai") == {}


@pytest.mark.parametrize(
    "value",
    ["date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"],
)
def test_openai_accepts_documented_formats(value):
    assert _sev(_obj(s={"type": "string", "format": value}), "openai") == {}


def test_openai_rejects_the_uri_format():
    # Anthropic lists uri; OpenAI does not.
    schema = _obj(s={"type": "string", "format": "uri"})
    assert _sev(schema, "openai") == {"openai-unsupported-format": "error"}


def test_openai_rejects_unique_items_only_when_true():
    xs = {"type": "array", "items": {"type": "string"}}
    unique = _obj(xs={**xs, "uniqueItems": True})
    assert _sev(unique, "openai") == {"openai-no-uniqueItems": "error"}
    assert _sev(_obj(xs={**xs, "uniqueItems": False}), "openai") == {}


def test_openai_accepts_documented_constraints_and_recursion():
    node = _obj(
        n={"type": "number", "minimum": 0, "exclusiveMaximum": 9, "multipleOf": 1},
        xs={"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4},
        s={"type": "string", "pattern": "^a$"},
        next={"anyOf": [{"$ref": "#"}, {"type": "null"}]},
    )
    assert _sev(node, "openai") == {}


# --- Gemini: aistudio.google.com/docs/structured-output#json-schema-support -----


def test_gemini_accepts_any_of_open_maps_and_plain_refs():
    # All three are in the docs' supported list.
    schema = {
        **_obj(
            u={"anyOf": _UNION},
            m={"type": "object", "additionalProperties": {"type": "string"}},
            r={"$ref": "#/$defs/A"},
        ),
        "$defs": {"A": {"type": "string"}},
    }
    assert _sev(schema, "gemini") == {}


def test_gemini_recursion_warning_gives_the_stricter_generate_content_rule():
    schema = {"$ref": "#/$defs/N", "$defs": {"N": _obj(next={"$ref": "#/$defs/N"})}}
    assert "non-required" in lint(schema, "gemini")[0].reason


def test_gemini_live_probe_sends_json_schema_not_the_old_schema_object(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    schema = {**_obj(x={"$ref": "#/$defs/A"}), "$defs": {"A": _obj()}}
    config = live._build_request("gemini", schema)[1]["generationConfig"]
    assert config["responseJsonSchema"] == schema
    assert "responseSchema" not in config


@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
def test_recursion_through_an_anchor_is_found(provider):
    node = {**_obj(next={"$ref": "#Node"}), "$anchor": "Node"}
    schema = {**_obj(head={"$ref": "#Node"}), "$defs": {"N": node}}
    assert [f.json_pointer for f in lint(schema, provider)] == ["#/$defs/N/properties/next/$ref"]
    plain = {**_obj(head={"$ref": "#Leaf"}), "$defs": {"L": {**_obj(), "$anchor": "Leaf"}}}
    assert _sev(plain, provider) == {}


@pytest.mark.parametrize("anchor", ["", 5, None])
def test_an_empty_or_malformed_anchor_does_not_hide_a_loop(anchor):
    schema = _obj(me={"$ref": "#"}, x={"type": "string", "$anchor": anchor})
    assert _sev(schema, "gemini") == {"gemini-ref-recursion-risk": "warning"}


def test_gemini_recursion_only_warns():
    # Supported (the docs have an example), with advice to keep the reference optional.
    schema = _obj(child={"anyOf": [{"$ref": "#"}, {"type": "null"}]})
    assert _sev(schema, "gemini") == {"gemini-ref-recursion-risk": "warning"}


@pytest.mark.parametrize("keyword", ["anyOf", "oneOf"])
def test_gemini_ignores_unions_beside_type(keyword):
    schema = _obj(x={"type": "object", keyword: [_obj(), _obj()]})
    got = _sev(schema, "gemini")
    assert got[f"gemini-{keyword.lower()}-ignored-beside-type"] == "warning"
    assert set(got.values()) == {"warning"}


def test_gemini_one_of_warns_that_exclusivity_is_not_enforced():
    schema = _obj(x={"oneOf": [{"type": "string"}, {"type": "integer"}]})
    findings = lint(schema, "gemini")
    assert [(f.rule_id, f.severity) for f in findings] == [("gemini-oneof-unsupported", "warning")]
    assert "like 'anyOf'" in findings[0].reason


@pytest.mark.parametrize(
    ("keyword", "value"),
    [
        ("allOf", [{"type": "string"}]),
        ("minLength", 1),
        ("maxLength", 1),
        ("minProperties", 1),
        ("maxProperties", 1),
        ("uniqueItems", True),
        ("contains", {"type": "string"}),
        ("minContains", 1),
        ("maxContains", 1),
    ],
)
def test_gemini_warns_on_keywords_it_ignores(keyword, value):
    schema = _obj(x={keyword: value})
    assert _sev(schema, "gemini") == {f"gemini-ignores-{keyword}": "warning"}
    assert repair(schema, "gemini")[0] == schema


# --- Mistral: docs.mistral.ai .../structured-output/custom ---------------------


def test_mistral_rules_come_from_an_example_so_only_warn():
    # The docs show one strict example. They never say either shape is required.
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    findings = lint(schema, "mistral")
    assert {f.rule_id: f.severity for f in findings} == {
        "mistral-additional-properties-false": "warning",
        "mistral-all-properties-required": "warning",
    }
    assert all("Weak source" in f.reason for f in findings)
    assert repair(schema, "mistral")[0] == schema


# --- Cohere: docs.cohere.com/docs/structured-outputs ---------------------------


@pytest.mark.parametrize("value", ["date-time", "uuid", "date", "time"])
def test_cohere_accepts_documented_formats(value):
    assert _sev(_obj(s={"type": "string", "format": value}), "cohere") == {}


def test_cohere_new_rules_warn_because_the_docs_do_not_say_what_happens():
    email = _obj(s={"type": "string", "format": "email"})
    assert _sev(email, "cohere") == {"cohere-unsupported-format": "warning"}
    anchored = _obj(s={"type": "string", "pattern": "^[a-z]+$"})
    assert _sev(anchored, "cohere") == {"cohere-pattern-anchors": "warning"}
    lookahead = _obj(s={"type": "string", "pattern": "(?=a)b"})
    assert _sev(lookahead, "cohere") == {"cohere-pattern-anchors": "warning"}
    assert _sev(_obj(s={"type": "string", "pattern": "[a-z]+"}), "cohere") == {}


@pytest.mark.parametrize("pattern", [r"\^literal", r"\$literal", "[$]", "[^abc]", r"price\$[0-9]+"])
def test_cohere_does_not_take_a_literal_caret_or_dollar_for_an_anchor(pattern):
    assert _sev(_obj(s={"type": "string", "pattern": pattern}), "cohere") == {}


@pytest.mark.parametrize("pattern", ["^x", "x$", "^[a-z]+$", "(?=foo)", "(?!bar)"])
def test_cohere_finds_every_anchor_and_lookaround(pattern):
    schema = _obj(xs={"type": "array", "items": {"type": "string", "pattern": pattern}})
    assert _sev(schema, "cohere") == {"cohere-pattern-anchors": "warning"}


@pytest.mark.parametrize(
    "extra",
    [
        {"default": {"pattern": "^literal"}},
        {"const": {"pattern": "^x$"}},
        {"enum": [{"pattern": "^a"}, {"pattern": "b$"}]},
        {"examples": [{"pattern": "^ex"}]},
        {"x-meta": {"pattern": "^custom$"}},
    ],
)
def test_cohere_ignores_a_pattern_that_is_data(extra):
    """Only a ``pattern`` keyword of a schema is a regex. In a value it is plain data."""
    assert _sev(_obj(s={"type": "object", "required": ["a"], **extra}), "cohere") == {}


# --- Every pack ----------------------------------------------------------------

@pytest.mark.parametrize("value", [True, False, None, 5, "name", {}, [["x"]], [{}], ["a", 1]])
@pytest.mark.parametrize("on_root", [True, False])
def test_a_required_that_is_not_a_list_of_strings_is_one_error(on_root, value):
    schema = _obj(name={"type": "string"})
    node = schema if on_root else schema["properties"]["name"]
    node["required"] = value
    pointer = "#/required" if on_root else "#/properties/name/required"

    for provider in PROVIDERS:
        findings = lint(schema, provider)
        assert [(f.rule_id, f.severity, f.json_pointer) for f in findings] == [
            (f"{provider}-malformed-required", "error", pointer)
        ]
        fixed, report = repair(schema, provider)
        assert fixed == schema
        assert report["manual_required"] == [f"{provider}-malformed-required @ {pointer}"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_property_named_required_is_not_the_keyword(provider):
    assert _sev(_obj(required={"type": "boolean"}), provider) == {}


_DOCS_HOSTS = {
    "openai": ("developers.openai.com", "github.com/openai/openai-python"),
    "anthropic": ("platform.claude.com",),
    "gemini": ("aistudio.google.com",),
    "mistral": ("docs.mistral.ai",),
    "cohere": ("docs.cohere.com",),
}


@pytest.mark.parametrize("provider", PROVIDERS)
def test_an_error_must_cite_the_provider_itself(provider):
    # A third-party bug report misstated several limits. It may back a warning, not an error.
    for rule in load_rule_pack(provider)["rules"]:
        if rule["severity"] == "error":
            source = rule["doc_url"].removeprefix("https://")
            hosts = _DOCS_HOSTS[provider]
            if rule["kind"] == "required_must_be_names":  # not valid JSON Schema anywhere
                hosts = ("json-schema.org",)
            assert source.startswith(hosts), rule["id"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_warning_never_offers_an_automatic_repair(provider):
    for rule in load_rule_pack(provider)["rules"]:
        assert rule["severity"] == "error" or rule["auto_repair"] == "manual", rule["id"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_rule_ids_are_unique_and_named_for_their_provider(provider):
    ids = [rule["id"] for rule in load_rule_pack(provider)["rules"]]
    assert len(ids) == len(set(ids))
    assert all(i.startswith(f"{provider}-") for i in ids)


@pytest.mark.parametrize(
    "extra",
    [
        {"properties": {"a": {"type": "string"}}},
        {"properties": {"a": {"type": "string"}}, "additionalProperties": True},
        {"additionalProperties": {"type": "string"}},
        {},
    ],
)
def test_repair_reports_closing_an_object_as_lossy(extra):
    fixed, report = repair(_obj(o={"type": "object", **extra}), "anthropic")
    assert fixed["properties"]["o"]["additionalProperties"] is False
    assert report["lossy"] == report["auto_fixed"] != []
