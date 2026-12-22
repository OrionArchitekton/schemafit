"""Lint rules reproduce the cited, real-world provider 400s."""

from __future__ import annotations

import pytest

from schemafit import has_errors, lint, lint_multi
from schemafit.linter import PROVIDERS, apply_rule


def _ids(findings):
    return {f.rule_id for f in findings}


# --- Anthropic: schema limits (per-rule cases live in test_provider_docs_rules.py) ---

def test_anthropic_rejects_validation_keywords():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "pattern": "^x"},
            "email": {"type": "string", "format": "email"},
            "age": {"type": "integer", "minimum": 0, "maximum": 120},
        },
        "required": ["name", "email", "age"],
    }
    findings = lint(schema, "anthropic")
    assert has_errors(findings)
    # pattern and format are supported, so only the numeric range is reported
    assert _ids(findings) == {"anthropic-no-minimum", "anthropic-no-maximum"}


def test_anthropic_pointer_is_precise():
    schema = {"type": "object", "properties": {"age": {"type": "integer", "minimum": 1}}}
    findings = [f for f in lint(schema, "anthropic") if f.rule_id == "anthropic-no-minimum"]
    assert len(findings) == 1
    assert findings[0].json_pointer == "#/properties/age/minimum"


# --- OpenAI: strict structured-output constraints ------------------------------

def test_openai_requires_additional_properties_false():
    # claude-task-master#1522: additionalProperties is required to be false
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    findings = lint(schema, "openai")
    assert "openai-additional-properties-false" in _ids(findings)
    assert has_errors(findings)


def test_openai_forbids_oneof_in_array_items_only():
    # Reported once: this rule covers array items, openai-no-oneof covers the rest
    bad = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "xs": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "integer"}]}}
        },
        "required": ["xs"],
    }
    assert "openai-no-oneof-in-array-items" in _ids(lint(bad, "openai"))

    # oneOf NOT inside array items must not trip this rule
    ok_ctx = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
        "required": ["choice"],
    }
    assert "openai-no-oneof-in-array-items" not in _ids(lint(ok_ctx, "openai"))


def test_openai_all_properties_required():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
        "required": ["a"],
    }
    findings = [f for f in lint(schema, "openai") if f.rule_id == "openai-all-properties-required"]
    assert len(findings) == 1
    assert findings[0].keyword == "b"  # the missing one


# --- Gemini: documented limits are ignored keywords, never rejections ----------

def test_gemini_recursive_ref_is_warning_not_error():
    schema = {"type": "object", "properties": {"self": {"$ref": "#"}}}
    findings = [f for f in lint(schema, "gemini") if f.rule_id == "gemini-ref-recursion-risk"]
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    # a warning alone does not fail CI
    assert not has_errors(findings)


# --- Clean schemas pass --------------------------------------------------------

def test_clean_schema_passes_all_providers():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"name": {"type": "string"}, "age": {"type": "integer"}},
        "required": ["name", "age"],
    }
    results = lint_multi(schema, list(PROVIDERS))
    for provider, findings in results.items():
        assert not has_errors(findings), f"{provider} unexpectedly failed: {findings}"


def test_unknown_provider_raises():
    # 'mistral'/'cohere' became valid in v0.3 — use a still-unknown provider.
    with pytest.raises(ValueError):
        lint({}, "bedrock")


def test_divergence_is_provider_specific():
    # One schema, different verdicts per provider — the whole point of the tool.
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "age": {"type": "integer", "minimum": 1},
            "name": {"type": "string", "minLength": 1},
        },
        "required": ["age", "name"],
    }
    results = lint_multi(schema, list(PROVIDERS))
    assert not has_errors(results["openai"])   # supports both keywords
    assert has_errors(results["anthropic"])    # minimum is rejected (400 -> error)
    assert not has_errors(results["gemini"])   # minLength is ignored -> warning, not error
    assert any(f.rule_id == "gemini-ignores-minLength" for f in results["gemini"])


def test_array_with_properties_not_treated_as_object():
    # Regression: a non-object schema carrying a stray 'properties' key must not
    # trigger OpenAI object rules (would be a false positive + bad repair).
    schema = {"type": "array", "items": {"type": "string"}, "properties": {"x": {"type": "string"}}}
    ids = _ids(lint(schema, "openai"))
    assert "openai-additional-properties-false" not in ids
    assert "openai-all-properties-required" not in ids


def test_forbidden_keyword_found_in_dependent_schemas():
    # Regression: forbidden keywords hidden in dependentSchemas must be caught
    # (false-negative = CI green then runtime 400).
    schema = {
        "type": "object",
        "dependentSchemas": {"a": {"properties": {"b": {"type": "string", "minLength": 3}}}},
    }
    assert "anthropic-no-minLength" in _ids(lint(schema, "anthropic"))


# --- v0.4 structural rules (Cohere TIGHT) exercised directly on dicts ----------

def test_root_must_be_object_cohere():
    # Root not object -> cohere-root-must-be-object
    bad = {"type": "array", "items": {"type": "string"}}
    got = _ids(lint(bad, "cohere"))
    assert "cohere-root-must-be-object" in got
    assert has_errors(lint(bad, "cohere"))

    # Implicit root object (only `properties`, no explicit `type: object`) is
    # rejected by Cohere at runtime, so it must also be flagged.
    implicit = {"properties": {"id": {"type": "string"}}, "required": ["id"]}
    assert "cohere-root-must-be-object" in _ids(lint(implicit, "cohere"))
    assert has_errors(lint(implicit, "cohere"))

    # Union/nullable root type (`["object", "null"]`) is not a literal
    # `type: object` and is likewise rejected.
    union = {"type": ["object", "null"], "properties": {"id": {"type": "string"}}}
    assert "cohere-root-must-be-object" in _ids(lint(union, "cohere"))
    assert has_errors(lint(union, "cohere"))


def test_object_min_one_required_cohere():
    # Object (root or nested) with properties but empty/missing required -> fires
    bad_root = {"type": "object", "properties": {"a": {"type": "string"}}}
    bad_nested = {
        "type": "object",
        "properties": {"top": {"type": "object", "properties": {"x": {"type": "string"}}}},
        "required": ["top"],
    }
    assert "cohere-object-min-required" in _ids(lint(bad_root, "cohere"))
    assert "cohere-object-min-required" in _ids(lint(bad_nested, "cohere"))


def test_structural_good_cohere_passes():
    good = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
    }
    assert not has_errors(lint(good, "cohere"))


def test_open_map_rule_kind_still_works_for_custom_packs():
    # No built-in pack uses this kind any more; rule files that do must keep working.
    rule = {"id": "x-open-map", "kind": "forbidden_additional_properties_schema"}
    node = {"type": "object", "additionalProperties": {"type": "string"}}
    findings = apply_rule(rule, "gemini", [("#", node, frozenset())])
    assert [f.json_pointer for f in findings] == ["#/additionalProperties"]
