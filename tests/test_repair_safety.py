"""Repair must never turn a schema that accepts something into one that accepts nothing.

``jsonschema`` decides what is valid here, so schemafit does not check itself.
"""

from __future__ import annotations

import contextlib
import json
import random

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from schemafit import PROVIDERS, repair

STRING = {"type": "string"}
INTEGER = {"type": "integer"}


_ELSEWHERE = "https://example.com/other"
# With a registry of its own, jsonschema never downloads a remote ``$ref``. The other
# document points back at this one, which schemafit cannot know.
_REGISTRY = Registry().with_resource(
    _ELSEWHERE, DRAFT202012.create_resource({"$ref": "https://example.com/s#/$defs/X"})
)


def _validator(schema: object) -> Draft202012Validator:
    return Draft202012Validator(schema, registry=_REGISTRY)


def _valid(schema: object, value: object) -> bool:
    return _validator(schema).is_valid(value)


def _open(properties: dict | None = None, required: tuple = (), **more: object) -> dict:
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        **more,
    }


def _closed(properties: dict | None = None, required: tuple = (), **more: object) -> dict:
    return _open(properties, required, additionalProperties=False, **more)


# One Python object used in two places, as code that builds schemas often does.
_REUSED = _open({"a": STRING}, ("a",))

# name -> (schema, a value it accepts, providers whose repair has to leave something)
CASES: dict[str, tuple[dict, object, set[str]]] = {
    # An optional property that cannot have a value must not become required.
    "recursive": (
        _closed({"v": STRING, "next": {"$ref": "#"}}, ("v",)),
        {"v": "x"},
        {"openai"},
    ),
    "recursive in pairs": (
        _closed(
            {"a": STRING, "p": {"$ref": "#/$defs/P"}},
            ("a",),
            **{
                "$defs": {
                    "P": _closed({"q": {"$ref": "#/$defs/Q"}}, ("q",)),
                    "Q": _closed({"p": {"$ref": "#/$defs/P"}}, ("p",)),
                }
            },
        ),
        {"a": "x"},
        {"openai"},
    ),
    "a reference straight back to itself": (
        _closed(
            {"a": STRING, "b": {"anyOf": [{"$ref": "#/properties/b"}, {"type": "null"}]}}, ("a",)
        ),
        {"a": "x"},
        {"openai"},
    ),
    "false": (_closed({"a": STRING, "b": False}, ("a",)), {"a": "x"}, {"openai"}),
    "type against anyOf": (
        _closed({"a": STRING, "b": {"type": "array", "anyOf": [STRING]}}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    "bounds that exclude each other": (
        _closed({"a": STRING, "b": {**INTEGER, "minimum": 5, "maximum": 1}}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    "lengths that exclude each other": (
        _closed({"a": STRING, "b": {**STRING, "minLength": 5, "maxLength": 1}}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    "enum outside its type": (
        _closed({"a": STRING, "b": {**STRING, "enum": [1]}}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    "empty enum": (_closed({"a": STRING, "b": {"enum": []}}, ("a",)), {"a": "x"}, {"openai"}),
    "impossible items": (
        _closed({"a": STRING, "b": {"type": "array", "minItems": 1, "items": False}}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    "impossible inside": (
        _closed({"a": STRING, "b": _closed({}, ("ghost",))}, ("a",)),
        {"a": "x"},
        {"openai"},
    ),
    # Dropping uniqueItems would make this one possible, but it never was before.
    "impossible until a constraint is dropped": (
        _closed(
            {
                "a": STRING,
                "b": {"type": "array", "minItems": 2, "uniqueItems": True, "items": {"const": 0}},
            },
            ("a",),
        ),
        {"a": "x"},
        {"openai"},
    ),
    # Something else forbids the optional property, or limits how many there are.
    "maxProperties": (
        _closed({"a": STRING, "b": STRING}, ("a",), maxProperties=1),
        {"a": "x"},
        {"openai"},
    ),
    "propertyNames": (
        _closed({"a": STRING, "long": STRING}, ("a",), propertyNames={"maxLength": 1}),
        {"a": "x"},
        {"openai"},
    ),
    "patternProperties": (
        _closed({"a": STRING, "b": STRING}, ("a",), patternProperties={"^b": INTEGER}),
        {"a": "x"},
        {"openai"},
    ),
    "dependentRequired on an impossible name": (
        _closed(
            {"a": STRING, "b": STRING, "c": False}, ("a",), dependentRequired={"b": ["c"]}
        ),
        {"a": "x"},
        {"openai"},
    ),
    "dependentSchemas": (
        _closed(
            {"a": STRING, "b": STRING},
            ("a",),
            dependentSchemas={"b": {"properties": {"a": INTEGER}}},
        ),
        {"a": "x"},
        {"openai"},
    ),
    "not": (
        _closed({"a": STRING, "b": STRING}, ("a",), **{"not": {"required": ["b"]}}),
        {"a": "x"},
        {"openai"},
    ),
    "if": (
        _closed(
            {"a": STRING, "b": STRING},
            ("a",),
            **{"if": {"required": ["b"]}, "then": {"properties": {"a": INTEGER}}},
        ),
        {"a": "x"},
        {"openai"},
    ),
    "allOf": (
        _closed({"a": STRING, "b": STRING}, ("a",), allOf=[{"properties": {"b": False}}]),
        {"a": "x"},
        {"openai"},
    ),
    "oneOf, exactly one name": (
        _closed(
            {"a": STRING, "b": STRING}, oneOf=[{"required": ["a"]}, {"required": ["b"]}]
        ),
        {"a": "x"},
        {"openai"},
    ),
    # Closing an object that needs a property it does not list.
    "required but not listed": (
        _open({"a": STRING}, ("a", "ghost")),
        {"a": "x", "ghost": 1},
        {"openai", "anthropic"},
    ),
    "minProperties, nothing listed": (
        {"type": "object", "minProperties": 1},
        {"k": 1},
        {"openai", "anthropic"},
    ),
    "minProperties above the listed": (
        _open({"a": STRING}, ("a",), minProperties=2),
        {"a": "x", "k": 1},
        {"openai", "anthropic"},
    ),
    "dependentRequired on an unlisted name": (
        _open({"a": STRING}, ("a",), dependentRequired={"a": ["ghost"]}),
        {"a": "x", "ghost": 1},
        {"openai", "anthropic"},
    ),
    "uniqueItems": (
        {
            "type": "array",
            "minItems": 2,
            "uniqueItems": True,
            "items": {"type": "object", "properties": {}},
        },
        [{}, {"k": 1}],
        {"openai", "anthropic"},
    ),
    "const": ({"type": "object", "const": {"a": 1}}, {"a": 1}, {"openai", "anthropic"}),
    "enum": ({"type": "object", "enum": [{"a": 1}]}, {"a": 1}, {"openai", "anthropic"}),
    "const further up": (
        {"const": {"x": {"k": 1}}, "properties": {"x": {"type": "object"}}},
        {"x": {"k": 1}},
        {"openai", "anthropic"},
    ),
    # Repair replaces or cannot follow what a reference points to.
    "$ref to additionalProperties": (
        _open({"x": {"$ref": "#/additionalProperties"}}, ("x",), additionalProperties=STRING),
        {"x": "s"},
        {"openai", "anthropic"},
    ),
    "$ref to additionalProperties: true": (
        _open({"x": {"$ref": "#/additionalProperties"}}, ("x",), additionalProperties=True),
        {"x": "s"},
        {"openai", "anthropic"},
    ),
    "$ref through $id": (
        {
            "$id": "https://example.com/s",
            "allOf": [
                {"$ref": "https://example.com/s#/$defs/A"},
                {"$ref": "https://example.com/s#/$defs/B"},
            ],
            "$defs": {"A": _open({"a": STRING}, ("a",)), "B": _open({"b": STRING}, ("b",))},
        },
        {"a": "x", "b": "x"},
        {"openai", "anthropic"},
    ),
    "one object used in two places": (
        _closed(
            {"x": _REUSED, "y": {"allOf": [_REUSED, _open({"b": STRING}, ("b",))]}}, ("x", "y")
        ),
        {"x": {"a": "x"}, "y": {"a": "x", "b": "x"}},
        {"openai", "anthropic"},
    ),
    # Loosening one part makes the whole stricter.
    "oneOf, branches overlap once stripped": (
        {"oneOf": [{**INTEGER, "minimum": 5}, {**INTEGER, "maximum": 4}]},
        7,
        {"anthropic", "cohere"},
    ),
    "oneOf, branches overlap once filled": (
        _closed(
            {
                "x": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"oneOf": [_open({"a": INTEGER}), _open({"a": INTEGER}, ("a",))]},
                }
            },
            ("x",),
        ),
        {"x": [{}]},
        {"openai", "anthropic"},
    ),
    "maxContains": (
        {"enum": [[5, 0]], "contains": {"minimum": 5}, "maxContains": 1},
        [5, 0],
        {"anthropic", "cohere"},
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_repair_leaves_what_it_cannot_show_is_safe(name):
    schema, value, left_by = CASES[name]
    assert _valid(schema, value)
    for provider in PROVIDERS:
        fixed, report = repair(schema, provider)
        assert _valid(fixed, value), f"{provider}: {json.dumps(fixed)}"
        if provider in left_by:
            assert report["manual_required"], provider


# --- The rule in general: many random schemas --------------------------------------

_SCALARS: list[object] = [
    True, False, {}, STRING, INTEGER, {"type": "null"}, {"type": "boolean"},
    {**STRING, "minLength": 2}, {**STRING, "minLength": 3, "maxLength": 1},
    {**STRING, "pattern": "^[a-z]+$"}, {**STRING, "pattern": "a^"}, {**STRING, "format": "sku"},
    {**INTEGER, "minimum": 5}, {**INTEGER, "maximum": 4}, {**INTEGER, "minimum": 9, "maximum": 1},
    {**INTEGER, "exclusiveMinimum": 0, "multipleOf": 5}, {"type": ["integer", "null"]},
    {"enum": ["x", 7]}, {**STRING, "enum": [1]}, {"enum": []}, {"const": 0}, {"const": {"a": 0}},
    {"type": "object"}, {"type": "object", "enum": [{"a": 0, "b": "xy"}]},
]  # fmt: skip
_REFS = [
    "#/$defs/X", "#/$defs/Y", "#/$defs/X", "#/$defs/Y", "#", "#why", "#/properties/a",
    "#/additionalProperties", "https://example.com/s#/$defs/X", _ELSEWHERE,
]  # fmt: skip
_EXTRAS = ("additionalProperties", "unevaluatedProperties")
# Endings of the rules whose fix adds something instead of dropping a constraint.
_KEEPS = ("-additional-properties-false", "-all-properties-required")
_VALUES = [None, True, 0, 4, 7, 10, "", "x", "xy", [], [0], [7, 0], {}, {"a": 0}, {"k": 0}]


def _random_object(rng: random.Random, depth: int) -> dict:
    names = rng.choice([[], ["a"], ["b"], ["a", "b"], ["b", "a"]])
    node: dict = {"type": rng.choice(["object", "object", ["object", "null"]])}
    if names or rng.random() < 0.5:
        node["properties"] = {name: _random_schema(rng, depth - 1) for name in names}
        if rng.random() < 0.2:
            del node["type"]
    if rng.random() < 0.7:
        node["required"] = [n for n in [*names, "k"] if rng.random() < (0.1 if n == "k" else 0.5)]
    if rng.random() < 0.3:
        node["additionalProperties"] = rng.choice([True, False, _random_schema(rng, depth - 1)])
    for keyword in ("minProperties", "maxProperties"):
        if rng.random() < 0.08:
            node[keyword] = rng.choice([0, 1, 2, 3])
    return node


def _random_schema(rng: random.Random, depth: int) -> object:
    if depth <= 0 or rng.random() < 0.15:
        return rng.choice(_SCALARS)

    def sub() -> object:
        return _random_schema(rng, depth - 1)

    kind = rng.random()
    if kind < 0.55:
        node = _random_object(rng, depth)
    elif kind < 0.65:
        node = {"type": "array", "items": sub()}
        if rng.random() < 0.3:
            node["minItems"] = rng.choice([0, 1, 2])
        if rng.random() < 0.2:
            node["uniqueItems"] = True
    elif kind < 0.75:
        node = {"$ref": rng.choice(_REFS)}
    elif kind < 0.85:
        other = rng.choice([{"type": "null"}, sub()])
        node = {rng.choice(["anyOf", "anyOf", "oneOf"]): [sub(), other]}
    else:
        node = {}
    if rng.random() < 0.3:
        keyword = rng.choice(
            ["allOf", "allOf", "anyOf", "oneOf", "$ref", "not", "if", "then", "contains",
             "dependentSchemas", "dependentRequired", "patternProperties", "propertyNames",
             "prefixItems", "maxContains", "const", "x-ui", "unevaluatedProperties"]
        )  # fmt: skip
        node[keyword] = {
            "allOf": lambda: [sub() for _ in range(rng.choice([1, 2]))],
            "anyOf": lambda: [sub() for _ in range(rng.choice([1, 2]))],
            "oneOf": lambda: [sub(), rng.choice([{"required": ["b"]}, sub()])],
            "$ref": lambda: rng.choice(_REFS),
            "not": lambda: rng.choice([{"required": [rng.choice("ab")]}, sub()]),
            "if": lambda: rng.choice([{"required": [rng.choice("ab")]}, sub()]),
            "dependentSchemas": lambda: {rng.choice("ab"): sub()},
            "dependentRequired": lambda: {rng.choice("ab"): [rng.choice("abk")]},
            "patternProperties": lambda: {"^[ab]": sub()},
            "prefixItems": lambda: [sub()],
            "maxContains": lambda: 1,
            "const": lambda: rng.choice([0, {"a": 0}, {"a": 0, "b": 0}, {"k": 0}, [7, 0]]),
            "x-ui": lambda: "card",
        }.get(keyword, sub)()
        if keyword == "if":
            node["then"] = sub()
        if keyword == "maxContains":
            node.update({"contains": sub(), "enum": [[7, 0], [0, 10], [{}, {"k": 1}]]})
    return node


def _random_root(rng: random.Random) -> dict:
    root = _random_schema(rng, 3)
    root = dict(root) if isinstance(root, dict) else {"allOf": [root]}
    root["$defs"] = {
        "X": _random_object(rng, 2),
        "Y": {**_random_object(rng, 2), "$anchor": "why"},
    }
    # Every reference has to lead somewhere, or no validator can judge the schema.
    text = json.dumps(root)
    if "https://example.com/" in text:
        root["$id"] = "https://example.com/s"
    if '"#/additionalProperties"' in text:
        root.setdefault("additionalProperties", rng.choice([True, STRING, {"type": "object"}]))
    if '"#/properties/a"' in text:
        root.setdefault("properties", {}).setdefault("a", STRING)
    return root


def _parts(rng: random.Random, schema: object, root: dict, depth: int) -> list[dict]:
    """The schemas that describe one value, taking one branch of each choice."""
    if not isinstance(schema, dict) or depth > 6:
        return []
    found = [schema]
    ref = str(schema.get("$ref", ""))
    target = {
        "#": root,
        "#why": root["$defs"]["Y"],
        _ELSEWHERE: root["$defs"]["X"],
        "#/properties/a": root.get("properties", {}).get("a"),
        "#/additionalProperties": root.get("additionalProperties"),
    }.get(ref, root["$defs"].get(ref[-1:]) if "/$defs/" in ref else None)
    chosen = [target, *schema.get("allOf", [])]
    chosen += [rng.choice(schema[key]) for key in ("anyOf", "oneOf") if key in schema]
    if rng.random() < 0.5:
        chosen += [schema.get("then"), *schema.get("dependentSchemas", {}).values()]
    for part in chosen:
        found += _parts(rng, part, root, depth + 1)
    return found


def _guess(rng: random.Random, schemas: list, root: dict, depth: int = 0) -> object:
    """A value that has a fair chance to fit all of ``schemas``."""
    parts = [part for schema in schemas for part in _parts(rng, schema, root, 0)]
    fixed = [value for p in parts for value in p.get("enum", [])]
    fixed += [p["const"] for p in parts if "const" in p]
    if fixed or depth > 5:
        return rng.choice(fixed or _VALUES)
    named = [p["type"] for p in parts if "type" in p]
    types = [{t} if isinstance(t, str) else set(t) for t in named]
    # Without a type, a schema for objects also accepts everything else.
    likely_object = any("properties" in p for p in parts) and rng.random() < 0.8
    allowed = set.intersection(*types) if types else {"object"} if likely_object else set()
    kind = rng.choice(sorted(allowed) or ["object", "array", "string", "integer", "null"])
    if kind == "object":
        listed = dict.fromkeys(name for p in parts for name in p.get("properties", {}))
        required = {name for p in parts for name in p.get("required", [])}
        share = rng.choice([0, 0.5, 1, 1])
        extra = ["k"] if rng.random() < 0.2 else []
        return {
            name: _guess(
                rng,
                [p["properties"][name] for p in parts if name in p.get("properties", {})]
                or [p[key] for p in parts for key in _EXTRAS if key in p],
                root,
                depth + 1,
            )
            for name in [*listed, *sorted(required - listed.keys()), *extra]
            if name in required or name in extra or rng.random() < share
        }
    if kind == "array":
        size = max([rng.choice([0, 1, 2]), *(p.get("minItems", 0) for p in parts)])
        items = []
        for i in range(size):
            first = [p["prefixItems"][i] for p in parts if len(p.get("prefixItems", [])) > i]
            rest = [p[key] for p in parts for key in ("items", "contains") if key in p]
            items.append(_guess(rng, first or rest, root, depth + 1))
        return items
    scalars = {"string": ["x", "xy"], "integer": [0, 5, 7], "null": [None]}
    return rng.choice(scalars.get(kind, [True]))


def _accepted(schema: object, values: list) -> list:
    """The values ``schema`` accepts."""
    validator, accepted = _validator(schema), []
    for value in values:
        # A reference that leads straight back to itself has no answer.
        with contextlib.suppress(RecursionError):
            if validator.is_valid(value):
                accepted.append(value)
    return accepted


def check_random_schemas(seed: int, count: int) -> dict[str, int]:
    """Repair ``count`` random schemas for every provider. Fails if one loses all its values."""
    rng = random.Random(seed)
    totals = dict.fromkeys(("schemas", "with a value", "changed", "partly left"), 0)
    for _ in range(count):
        schema = _random_root(rng)
        totals["schemas"] += 1
        before = _accepted(schema, [*_VALUES, *(_guess(rng, [schema], schema) for _ in range(12))])
        if not before:
            continue
        totals["with a value"] += 1
        for provider in PROVIDERS:
            fixed, report = repair(schema, provider)
            rules = [tag.split(" @ ")[0] for tag in report["auto_fixed"]]
            # Once a constraint is gone, a second run may show more to be possible.
            if all(rule.endswith(_KEEPS) for rule in rules):
                assert repair(fixed, provider)[0] == fixed, f"{provider}: {json.dumps(schema)}"
            if fixed == schema:
                continue
            totals["changed"] += 1
            totals["partly left"] += bool(report["manual_required"])
            if not _accepted(fixed, before):
                # Look for another value that both accept, for example one with every property.
                more = [_guess(rng, [side], side) for side in (schema, fixed) for _ in range(300)]
                assert _accepted(schema, _accepted(fixed, more)), (
                    f"{provider}: {json.dumps(schema)} became {json.dumps(fixed)}"
                )
    return totals


def test_repair_never_loses_every_valid_value():
    totals = check_random_schemas(seed=13, count=1500)
    # Guard against a test that checks nothing.
    assert totals["with a value"] > 800, totals
    assert totals["changed"] > 800, totals
