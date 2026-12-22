"""Repair must never turn a schema that accepts something into one that accepts nothing.

``jsonschema`` decides what is valid here, so schemafit does not check itself.
"""

from __future__ import annotations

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


# Properties that can have a value, but not one that repair can work out.
UNDECIDED = {
    "a pattern": {**STRING, "pattern": "^[a-z]+$"},
    "a number that is not next to a bound": {**INTEGER, "minimum": 1, "multipleOf": 7},
    "items that must differ": {
        "type": "array", "items": STRING, "minItems": 2, "uniqueItems": True,
    },
}  # fmt: skip


@pytest.mark.parametrize("name", UNDECIDED)
def test_repair_leaves_what_it_cannot_decide(name):
    schema = _closed({"a": STRING, "b": UNDECIDED[name]}, ("a",))
    fixed, report = repair(schema, "openai")
    assert fixed["required"] == ["a"]
    assert report["manual_reasons"] == {
        "openai-all-properties-required @ #/properties/b": "no value for it could be worked out"
    }


@pytest.mark.parametrize("malformed", [[[]], [{}], {}, [["string"], "string"], 5, None])
def test_repair_survives_a_malformed_type(malformed):
    schema = _closed({"a": STRING, "b": {"type": malformed, "items": {}}}, ("a",))
    for provider in PROVIDERS:
        repair(schema, provider)


def test_repair_says_in_words_what_no_longer_fits():
    schema = {
        "type": "object",
        "properties": {"a": STRING, "b": {"type": "array", "uniqueItems": True}},
        "required": ["b"],
    }
    report = repair(schema, "openai")[1]
    assert report["lossy_reasons"] == {
        "openai-additional-properties-false @ #": (
            "a value with a key that is not in properties no longer fits"
        ),
        "openai-all-properties-required @ #/properties/a": (
            "a value that leaves out 'a' no longer fits"
        ),
        "openai-no-uniqueItems @ #/properties/b/uniqueItems": (
            "'uniqueItems' is no longer checked, so more values fit"
        ),
    }
    assert sorted(report["lossy_reasons"]) == sorted(report["lossy"])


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
# The first one present says what an unlisted key may hold.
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


def _target(schema: dict, root: dict) -> object:
    """What the ``$ref`` of ``schema`` leads to."""
    ref = str(schema.get("$ref", ""))
    return {
        "#": root,
        "#why": root["$defs"]["Y"],
        _ELSEWHERE: root["$defs"]["X"],
        "#/properties/a": root.get("properties", {}).get("a"),
        "#/additionalProperties": root.get("additionalProperties"),
    }.get(ref, root["$defs"].get(ref[-1:]) if "/$defs/" in ref else None)


def _circular(schema: object, root: dict, above: tuple = ()) -> bool:
    """True if ``schema`` applies itself to the same value again."""
    if not isinstance(schema, dict):
        return False
    same_value = [_target(schema, root), *schema.get("dependentSchemas", {}).values()]
    same_value += [schema.get(key) for key in ("not", "if", "then")]
    same_value += [part for key in ("allOf", "anyOf", "oneOf") for part in schema.get(key, [])]
    return any(schema is other for other in above) or any(
        _circular(part, root, (*above, schema)) for part in same_value
    )


def _parts(rng: random.Random, schema: object, root: dict, depth: int) -> list[dict]:
    """The schemas that describe one value, taking one branch of each choice."""
    if not isinstance(schema, dict) or depth > 6:
        return []
    found = [schema]
    chosen = [_target(schema, root), *schema.get("allOf", [])]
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
                or [p[key] for p in parts for key in [k for k in _EXTRAS if k in p][:1]],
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
    validator = _validator(schema)
    return [value for value in values if validator.is_valid(value)]


def _places(schema: object, pointer: str = "#") -> dict[int, tuple[str, dict]]:
    """Every object in ``schema`` by identity, with the pointer that leads to it."""
    found = {id(schema): (pointer, schema)} if isinstance(schema, dict) else {}
    items = schema.items() if isinstance(schema, dict) else enumerate(schema)
    for key, item in items:
        if isinstance(item, dict | list):
            found |= _places(item, f"{pointer}/{key}")
    return found


def _refusals(validator: Draft202012Validator, value: object) -> list:
    """The single keywords that refuse ``value``, looking inside unions."""
    found = []
    for error in validator.iter_errors(value):
        inner = list(error.context)
        if error.validator == "unevaluatedProperties" and error.validator_value is not False:
            # jsonschema does not say why, so ask again for each of the values.
            below = validator.evolve(schema=error.validator_value)
            for item in error.instance.values():
                found += _refusals(below, item)
        while inner:
            deeper = inner.pop()
            inner += deeper.context
            if not deeper.context:
                found.append(deeper)
        if not error.context:
            found.append(error)
    return found


def unexplained_loss(schema: dict, fixed: dict, report: dict, value: object) -> str | None:
    """Why the report does not explain that ``value`` fits ``schema`` but not ``fixed``."""
    # A copy, because the generator uses one object in several places.
    before = dict(_places(json.loads(json.dumps(schema))).values())
    after = _places(fixed)
    explained = 0
    for error in _refusals(_validator(fixed), value):
        if id(error.schema) not in after:
            continue  # ``false``, or the other document
        pointer, node = after[id(error.schema)]
        keyword, old = error.validator, before[pointer]
        if keyword == "required":
            listed = old.get("required", [])
            needed = [
                (f"-all-properties-required @ {pointer}/properties/{name}", f"leaves out {name!r}")
                for name in node["required"]
                if name not in error.instance and name not in listed
            ]
        elif keyword == "additionalProperties" and old.get(keyword) is not False:
            place = f"{pointer}/{keyword}" if keyword in old else pointer
            words = "a key that is not in properties"
            needed = [(f"-additional-properties-false @ {place}", words)]
        elif keyword == "unevaluatedProperties" or old.get(keyword) == node[keyword]:
            continue  # not changed by repair, or looked into above
        else:
            return f"{keyword} at {pointer} changed"
        for ending, words in needed:
            if not any(
                tag.endswith(ending) and words in reason
                for tag, reason in report["lossy_reasons"].items()
            ):
                return f"no lossy entry {ending!r} with {words!r}"
            explained += 1
    return None if explained else "nothing repair changed refuses it"


def check_random_schemas(seed: int, count: int) -> dict[str, int]:
    """Repair ``count`` random schemas for every provider and check two things.

    (a) At least one value that fitted still fits.
    (b) Every value that no longer fits is explained by a lossy entry for that place.
    """
    rng = random.Random(seed)
    totals = dict.fromkeys(
        ("schemas", "with a value", "changed", "partly left",
         "values kept", "values explained", "circular"), 0,
    )  # fmt: skip
    for _ in range(count):
        schema = _random_root(rng)
        totals["schemas"] += 1
        if any(_circular(node, schema) for _pointer, node in _places(schema).values()):
            # It has no defined meaning, and the validator cannot judge it. CASES has one.
            totals["circular"] += 1
            continue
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
            kept = _accepted(fixed, before)
            totals["values kept"] += len(kept)
            for value in before:
                # Not ``value in kept``: Python calls 0 and False equal.
                if not any(value is other for other in kept):
                    problem = unexplained_loss(schema, fixed, report, value)
                    assert problem is None, (
                        f"{provider}: {problem}: {json.dumps(value)}: {json.dumps(schema)}"
                    )
                    totals["values explained"] += 1
            if not kept:
                # Look for another value that both accept, for example one with every property.
                more = (_guess(rng, [side], side) for _ in range(5000) for side in (schema, fixed))
                old, new = _validator(schema), _validator(fixed)
                assert any(new.is_valid(value) and old.is_valid(value) for value in more), (
                    f"{provider}: {json.dumps(schema)} became {json.dumps(fixed)}"
                )
    return totals


def test_repair_keeps_a_valid_value_and_explains_every_lost_one():
    totals = check_random_schemas(seed=13, count=1500)
    # Guard against a test that checks nothing.
    assert totals["with a value"] > 800, totals
    assert totals["changed"] > 800, totals
    assert totals["values explained"] > 800, totals
