"""Repair must never turn a schema that accepts something into one that accepts nothing.

``jsonschema`` decides what is valid here, so schemafit does not check itself.
"""

from __future__ import annotations

import copy
import enum
import json
import random
import sys
import time
from collections import OrderedDict
from decimal import Decimal

import pytest
from jsonschema import Draft7Validator, Draft202012Validator
from jsonschema.validators import validator_for
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from schemafit import PROVIDERS, lint, repair
from schemafit.linter import load_rule_pack
from schemafit.model import Finding
from schemafit.safety import Safety

STRING = {"type": "string"}
INTEGER = {"type": "integer"}


_ELSEWHERE = "https://example.com/other"
# With a registry of its own, jsonschema never downloads a remote ``$ref``. The other
# document points back at this one, which schemafit cannot know.
_REGISTRY = Registry().with_resources(
    (uri, DRAFT202012.create_resource(contents))
    for uri, contents in (
        (_ELSEWHERE, {"$ref": "https://example.com/s#/$defs/X"}),
        ("https://example.com/not", {"not": {"$ref": "https://example.com/s#/$defs/A"}}),
    )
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

# Another document, which points back into the schema at hand.
_HERE, _NOT_HERE = "https://example.com/s", "https://example.com/not"
NOT_A = {"not": {"$ref": "#/$defs/A"}}

_DRAFT_4, _DRAFT_7 = (f"http://json-schema.org/draft-0{n}/schema#" for n in (4, 7))
_DRAFT_2020 = "https://json-schema.org/draft/2020-12/schema"
# One item of any kind today. No value at all up to draft 2019-09, which has no
# ``prefixItems``, so that ``items: false`` allows no item.
_PAIR = {"type": "array", "minItems": 1, "prefixItems": [{}], "items": False}
_OLD_PAIR = {"$schema": _DRAFT_7, **_PAIR}


def _into_replaced(ref: str, replaced: dict) -> dict:
    """An open object with a property that refers into its ``additionalProperties``."""
    return {**_open({"x": {"$ref": ref}}, ("x",)), "additionalProperties": replaced}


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
    "an array as const": (
        {"type": "array", "items": _open({}), "const": [{"k": 1}]},
        [{"k": 1}],
        {"openai", "anthropic"},
    ),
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
    # A reference that leads to a place repair does not read.
    "not, in an unknown keyword": (
        {"$ref": "#/x", "x": NOT_A, "$defs": {"A": {"minimum": 5}}},
        1,
        {"anthropic", "cohere"},
    ),
    "not, and an $anchor that reads like its path": (
        {"$ref": "#/x", "x": NOT_A, "$defs": {"A": {"minimum": 5}, "B": {"$anchor": "/x"}}},
        1,
        {"anthropic", "cohere"},
    ),
    "allOf, in components": (
        {
            **_closed({"u": {"$ref": "#/components/schemas/User"}}, ("u",)),
            "components": {
                "schemas": {"User": {"allOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/B"}]}}
            },
            "$defs": {"A": _open({"a": STRING}, ("a",)), "B": _open({"b": STRING}, ("b",))},
        },
        {"u": {"a": "x", "b": "x"}},
        {"openai", "anthropic"},
    ),
    "not, in a group of definitions": (
        {"$ref": "#/$defs/group/Item", "$defs": {"group": {"Item": NOT_A}, "A": {"minimum": 5}}},
        1,
        {"anthropic", "cohere"},
    ),
    "not, in an example": (
        {"$ref": "#/examples/0", "examples": [NOT_A], "$defs": {"A": {"minimum": 5}}},
        1,
        {"anthropic", "cohere"},
    ),
    "not, in another document": (
        {"$id": _HERE, "$ref": _NOT_HERE, "$defs": {"A": {"minimum": 5}}},
        1,
        {"anthropic", "cohere"},
    ),
    "a reference to the value of a keyword": (
        _closed(
            {
                "x": {"$ref": "#/properties/y/uniqueItems"},
                "y": {"type": "array", "uniqueItems": True},
            },
            ("x", "y"),
        ),
        {"x": 1, "y": []},
        {"openai", "anthropic", "cohere"},
    ),
    # A reference into what closing the object replaces.
    "$ref into $defs there": (
        _into_replaced("#/additionalProperties/$defs/X", {"$defs": {"X": {}}}),
        {"x": 1},
        {"openai", "anthropic"},
    ),
    "$ref into definitions there": (
        _into_replaced("#/additionalProperties/definitions/X", {"definitions": {"X": {}}}),
        {"x": 1},
        {"openai", "anthropic"},
    ),
    "$ref to an escaped name there": (
        _into_replaced("#/additionalProperties/$defs/a~1b~0c%20d", {"$defs": {"a/b~c d": {}}}),
        {"x": 1},
        {"openai", "anthropic"},
    ),
    "$ref to an $anchor there": (
        _into_replaced("#deep", {"$defs": {"X": {"$anchor": "deep"}}}),
        {"x": 1},
        {"openai", "anthropic"},
    ),
    "$ref to an $anchor under a name with a percent code": (
        {
            **_closed({"x": {"$ref": "#n"}}),
            "$defs": {"%41": {"$anchor": "n", "enum": []}, "A": {}},
        },
        {},
        {"openai"},
    ),
    "$ref to a boolean there": (
        _into_replaced("#/additionalProperties/$defs/X", {"$defs": {"X": True}}),
        {"x": 1},
        {"openai", "anthropic"},
    ),
    "$ref into $defs deeper there": (
        _into_replaced(
            "#/additionalProperties/items/$defs/X", {"items": {"$defs": {"X": {}}}}
        ),
        {"x": 1},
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
    "a part in an older draft": (
        _closed({"v": {"$id": "https://example.com/v", **_OLD_PAIR}}, **{"$schema": _DRAFT_2020}),
        {},
        {"openai"},
    ),
    "a number with a point, which is no integer in draft-04": (
        _closed({"v": {"type": "integer", "enum": [1.0]}}, **{"$schema": _DRAFT_4}),
        {},
        {"openai"},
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


def test_repair_leaves_a_schema_with_an_anchor_that_is_used_twice():
    """Not in CASES, because it is not defined which of the two a reference means."""
    schema = {
        **_into_replaced("#deep", {"$defs": {"X": {"$anchor": "deep"}}}),
        "unevaluatedProperties": {"$anchor": "deep", **STRING},
    }
    for provider in PROVIDERS:
        assert repair(schema, provider)[0] == schema


def test_repair_fixes_a_schema_with_named_parts_from_zod():
    """Printed by ``z.toJSONSchema`` of zod/v4 3.25.76, with ``.meta({ id: "User" })``."""
    schema = json.loads(
        """{"$schema":"https://json-schema.org/draft/2020-12/schema","type":"object",
        "properties":{"lead":{"$ref":"#/$defs/User"},"deputy":{"$ref":"#/$defs/User"}},
        "required":["lead"],"$defs":{"User":{"id":"User","type":"object",
        "properties":{"name":{"type":"string"},"age":{"type":"number","minimum":0}},
        "required":["name"]}}}"""
    )
    for provider in ("openai", "anthropic"):
        fixed, report = repair(schema, provider)
        assert report["manual_reasons"] == {}
        assert not [f for f in lint(fixed, provider) if f.severity == "error"]
        assert fixed["$defs"]["User"]["id"] == "User"
    # In draft-04 an ``id`` changes where the references below it lead.
    old = {**schema, "$schema": "http://json-schema.org/draft-04/schema#"}
    fixed, report = repair(old, "openai")
    assert fixed == old
    assert "'id' at #/$defs/User" in report["manual_reasons"][report["manual_required"][0]]


@pytest.mark.parametrize(
    "draft",
    [
        "http://json-schema.org/draft-06/schema#",
        "http://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft/2019-09/schema",
    ],
)
def test_repair_leaves_arrays_that_an_older_draft_reads_differently(draft):
    """Without ``prefixItems``, ``items: false`` allows no item at all."""
    pair = {"type": "array", "minItems": 1, "prefixItems": [{}], "items": False}
    schema = _closed({"v": pair}, **{"$schema": draft})
    judge = validator_for(schema, default=None)
    assert judge is not Draft202012Validator and judge(schema).is_valid({})
    fixed, report = repair(schema, "openai")
    assert fixed == schema
    (reason,) = report["manual_reasons"].values()
    assert "'prefixItems' at #/properties/v is read differently in the draft" in reason
    # The step the line names works.
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    assert repair(schema, "openai")[0]["required"] == ["v"]
    # A list in ``items`` was the older way to write the same. One schema there never changed.
    for items, required in (([STRING], []), (STRING, ["v"])):
        array = {"type": "array", "minItems": 1, "items": items}
        fixed = repair(_closed({"v": array}, **{"$schema": draft}), "openai")[0]
        assert fixed["required"] == required


def _assert_nothing_changed(schema: dict, says: str) -> None:
    """Every provider that wants something fixed says the same about all of it."""
    lines = set()
    for provider in PROVIDERS:
        fixed, report = repair(schema, provider)
        assert fixed == schema and report["auto_fixed"] == [], provider
        lines |= set(report["manual_reasons"].values())
    (line,) = (line for line in lines if not line.startswith("there is no automatic fix"))
    assert line.startswith("repair changed nothing in this schema, because ")
    assert says in line and line.endswith(", then run repair again")


_OLD_OBJECT = {"$schema": _DRAFT_7, **_open({"q": STRING})}
# Where a part in another draft can stand. Each schema has other places to fix as well.
MIXED = {
    "a property": _open({"v": _OLD_OBJECT, "w": _open({"q": STRING})}),
    "additionalProperties": _open({"w": STRING}, additionalProperties=_OLD_OBJECT),
    "inside additionalProperties": _open(additionalProperties={"items": _OLD_OBJECT}),
    "items": _open({"w": {"type": "array", "items": _OLD_OBJECT}}),
    "a branch": _open({"w": {"anyOf": [_OLD_OBJECT, {"type": "null"}]}}),
    "a definition that nothing uses": _open({"w": STRING}, **{"$defs": {"D": _OLD_OBJECT}}),
    "a definition in a definition": _open(
        {"w": STRING}, **{"$defs": {"D": {**STRING, "$defs": {"E": _OLD_OBJECT}}}}
    ),
}


@pytest.mark.parametrize("name", MIXED)
@pytest.mark.parametrize("root", [None, _DRAFT_2020, _DRAFT_4])
def test_repair_changes_nothing_if_a_part_is_in_another_draft(name, root):
    schema = MIXED[name] if root is None else {**MIXED[name], "$schema": root}
    read_as = "draft-04" if root == _DRAFT_4 else "draft 2020-12"
    _assert_nothing_changed(schema, f"names draft-07, and the root is read as {read_as}")
    # The step the line names works.
    fixed, report = repair({**schema, "$schema": _DRAFT_7}, "openai")
    assert report["manual_reasons"] == {} and fixed["additionalProperties"] is False


_KNOWN = [
    f"{scheme}://json-schema.org/{draft}/schema{end}"
    for scheme in ("http", "https")
    for draft in ("draft-04", "draft-06", "draft-07", "draft/2019-09", "draft/2020-12")
    for end in ("", "#")
]
# The old address without a draft. ``jsonschema`` reads it as the newest draft and Ajv as
# draft-07. GenSON 1.4.0 writes the one with ``http`` and ``#`` by default.
_NO_DRAFT = [f"{scheme}://json-schema.org/schema{end}" for scheme in ("http", "https")
             for end in ("", "#")]  # fmt: skip


@pytest.mark.parametrize("name", _KNOWN)
def test_repair_works_in_every_known_draft(name):
    part = {**_open({"q": STRING}), "$schema": name.replace("https:", "http:").rstrip("#")}
    schema = {**_open({"v": part}), "$schema": name}
    fixed, report = repair(schema, "openai")
    assert report["manual_reasons"] == {}
    assert fixed["required"] == ["v"] and fixed["properties"]["v"]["required"] == ["q"]


def test_a_part_may_name_the_draft_that_a_root_without_one_is_read_in():
    schema = _open({"v": {**_open({"q": STRING}), "$schema": _DRAFT_2020}})
    assert repair(schema, "openai")[1]["manual_reasons"] == {}


@pytest.mark.parametrize(
    "name",
    [
        "https://example.com/draft/2020-12/internal-meta",
        "https://example.com/draft/2020-12/schema",
        "https://json-schema.org.example.com/draft/2020-12/schema",
        "https://json-schema.org/draft/2020-12/schema#/$defs/x",
        "https://json-schema.org/draft/2020-12/schema?x",
        "https://json-schema.org/draft/2020-12/schema\n",
        "https://json-schema.org/draft/2020-12/meta/core",
        "https://json-schema.org/draft/2021-01/schema",
        "https://json-schemaXorg/draft/2020-12/schema",
        *_NO_DRAFT,
        "http://json-schema.org/draft-03/schema#",  # has keywords that repair does not read
        "http://json-schema.org/draft-05/schema#",
        "draft/2020-12",
        "draft-07",
        "",
        None,
        5,
        [_DRAFT_2020],
    ],
    ids=repr,
)
@pytest.mark.parametrize("root", [None, _DRAFT_2020, _DRAFT_7])
def test_repair_changes_nothing_under_a_schema_name_it_does_not_know(name, root):
    schema = {**_open({"v": _PAIR}), "$schema": name}
    _assert_nothing_changed(schema, f"'$schema' at # is {name!r}, which is not a draft that")
    # The step the line names works.
    assert repair({**schema, "$schema": _DRAFT_2020}, "openai")[1]["manual_reasons"] == {}
    schema = _open({"v": {"$schema": name, **_PAIR}, "w": _open()})
    schema |= {"$schema": root} if root else {}
    _assert_nothing_changed(schema, f"'$schema' at #/properties/v is {name!r}, which is not")


@pytest.mark.parametrize("below", [None, *_NO_DRAFT])
@pytest.mark.parametrize("name", _NO_DRAFT)
def test_the_address_without_a_draft_is_not_read_as_the_newest_one(name, below):
    pair = {**_PAIR, "$schema": below} if below else _PAIR
    schema = {"$schema": name, **_closed({"v": pair})}
    del schema["required"]
    fixed, report = repair(schema, "openai")
    assert "required" not in fixed and len(report["manual_required"]) == 1
    for draft in (Draft7Validator, Draft202012Validator):
        assert draft(schema).is_valid({}) and draft(fixed).is_valid({})


def test_a_property_called_schema_names_no_draft():
    schema = _open({"$schema": STRING, "v": {"enum": [{"$schema": "x"}]}})
    fixed, report = repair(schema, "openai")
    assert report["manual_reasons"] == {} and fixed["required"] == ["$schema", "v"]


def _calls(function, *args: object) -> int:
    """How many functions a call runs, which is the same on every machine."""
    count = 0

    def counted(_frame, event, _arg):
        nonlocal count
        count += event == "call"

    sys.setprofile(counted)
    try:
        function(*args)
    finally:
        sys.setprofile(None)
    return count


@pytest.mark.parametrize("root", [None, _DRAFT_7])
def test_the_work_grows_with_the_schema_and_not_with_its_square(root):
    def calls(size: int) -> int:
        names = [f"D{i}" for i in range(size)]
        part = {"$schema": _DRAFT_7, "definitions": {name: _open({"q": STRING}) for name in names}}
        schema = _open({"w": STRING}, **{"$defs": {"D": part}})
        schema |= {"$schema": root} if root else {}
        return _calls(Safety, schema)

    assert calls(800) < 2.5 * calls(400)


# ``repair`` can work out a value for the first, and leaves the second for a person.
_LAST = {"plain": STRING, "pattern": {**STRING, "pattern": "^a"}}
# An older draft reads this differently, which is what the reason has to name.
_OLD_ARRAY = {"type": "array", "minItems": 1, "items": [STRING]}


def _long_chain(size: int, mixed: bool, last: dict) -> dict:
    """Definitions that each lead to the next one, listed in that order or not."""
    parts = [_open({"n": {"$ref": f"#/$defs/D{i + 1}"}}) for i in range(size - 1)] + [last]
    defs = [(f"D{i}", part) for i, part in enumerate(parts)]
    if mixed:
        random.Random(1).shuffle(defs)
    return _open({"r": {"$ref": "#/$defs/D0"}}, **{"$defs": dict(defs)})


@pytest.mark.parametrize("last", _LAST)
@pytest.mark.parametrize("mixed", [False, True], ids=["in order", "mixed"])
def test_a_chain_of_400_definitions_is_repaired_in_half_a_second(mixed, last):
    """0.6.0 needed one to eight seconds, except for a plain chain in order."""
    schema = _long_chain(400, mixed, _LAST[last])
    start = time.process_time()
    _fixed, report = repair(schema, "openai")
    took = time.process_time() - start
    assert len(report["manual_required"]) == (400 if last == "pattern" else 0)
    assert took < 0.5


@pytest.mark.parametrize(
    "more",
    [{}, {"$schema": _DRAFT_7}, {"$schema": _DRAFT_7, "definitions": {"unused": _OLD_ARRAY}}],
    ids=["2020-12", "draft-07", "draft-07 with an older array"],
)
@pytest.mark.parametrize("last", [*_LAST.values(), _OLD_ARRAY], ids=[*_LAST, "older array"])
@pytest.mark.parametrize("mixed", [False, True], ids=["in order", "mixed"])
def test_the_work_for_a_chain_grows_with_its_length(mixed, last, more):
    def calls(size: int) -> int:
        return _calls(repair, {**more, **_long_chain(size, mixed, last)}, "openai")

    assert calls(200) < 2.5 * calls(100)


@pytest.mark.parametrize("names", ["ab", "ba"])
def test_an_example_is_found_in_a_loop_wherever_the_search_begins(names):
    def array_of(name: str) -> dict:
        return {"type": "array", "minItems": 1, "items": {"$ref": f"#/$defs/{name}"}}

    defs = {"a": {"anyOf": [STRING, array_of("b")]}, "b": array_of("a")}
    schema = _closed(
        {name: {"$ref": f"#/$defs/{name}"} for name in names},
        **{"$defs": {name: defs[name] for name in names}},
    )
    assert repair(schema, "openai")[0]["required"] == list(names)


def test_the_reason_names_the_first_array_that_an_older_draft_reads_differently():
    def named(schema: dict) -> list[str]:
        reasons = repair({"$schema": _DRAFT_7, **schema}, "openai")[1]["manual_reasons"]
        return [reason.split(" is read")[0] for reason in reasons.values()]

    inner = _closed({"a": STRING, "b": _OLD_ARRAY, "c": _OLD_ARRAY}, ("a", "b", "c"))
    schema = _closed({"v": inner, "w": {"$ref": "#/properties/v"}})
    assert named(schema) == ["'items' at #/properties/v/properties/b"] * 2

    # First means over the fewest references, and only then in order, also in a loop.
    defs = {
        "Far": _closed({"far": {"$ref": "#/$defs/Loop"}}, ("far",)),
        "Loop": _closed({"far": {"$ref": "#/$defs/Far"}, "near": {"$ref": "#/$defs/Near"}},
                        ("far", "near")),
        "Near": _OLD_ARRAY,
    }  # fmt: skip
    schema = _closed({"v": {"$ref": "#/$defs/Loop"}, "w": _OLD_ARRAY}, **{"$defs": defs})
    assert named(schema) == ["'items' at #/$defs/Near", "'items' at #/properties/w"]

    # In order of the references, whatever the order of what they lead to.
    both = _closed({name: {"$ref": f"#/$defs/{name}"} for name in "ab"}, ("a", "b"))
    schema = _closed({"v": both}, **{"$defs": {"b": _OLD_ARRAY, "a": _OLD_ARRAY}})
    assert named(schema) == ["'items' at #/$defs/a"]


@pytest.mark.parametrize("draft", [_DRAFT_4, _DRAFT_7])
def test_a_number_with_a_point_is_not_shown_to_be_an_integer(draft):
    schema = _closed({"v": {"type": "integer", "enum": [1.0]}}, **{"$schema": draft})
    fixed, report = repair(schema, "openai")
    assert fixed == schema and report["manual_required"]
    schema["properties"]["v"]["type"] = "number"
    assert repair(schema, "openai")[0]["required"] == ["v"]


class Code(enum.IntEnum):
    OK = 1


class Color(enum.StrEnum):
    RED = "red"


class Ratio(float):
    pass


class Plain(enum.Enum):
    A = 1


@pytest.mark.parametrize(
    ("value", "types"),
    [
        (Code.OK, {"integer", "number"}),
        (True, {"boolean"}),
        (Ratio(0.5), {"number"}),
        (Ratio(2.0), {"number"}),  # no integer in draft-04
        (Color.RED, {"string"}),
        (("a", 1), {"array"}),
        (OrderedDict(a=1), {"object"}),
        (None, {"null"}),
        # Not JSON, so nothing is known about them.
        (Plain.A, set()),
        (Decimal(1), set()),
        (float("nan"), set()),
        (float("inf"), set()),
    ],
    ids=repr,
)
@pytest.mark.parametrize("keyword", ["enum", "const"])
def test_a_python_value_counts_as_what_json_makes_of_it(keyword, value, types):
    """Schemas built in Python can hold more than ``json.loads`` returns."""
    constant = [value] if keyword == "enum" else value
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        fixed, report = repair(_closed({"v": {"type": name, keyword: constant}}), "openai")
        assert (fixed["required"] == ["v"]) is (name in types), name
        left = "openai-all-properties-required @ #/properties/v" in report["manual_required"]
        assert left is (name not in types), name
        if types:
            (still_fits,) = _as_json({"v": value} if name in types else {})
            assert _valid(json.loads(json.dumps(fixed)), still_fits), name


def _as_json(*values: object) -> list:
    return json.loads(json.dumps(values))


@pytest.mark.parametrize("keyword", ["enum", "const"])
def test_a_tuple_is_an_array_that_describes_its_items(keyword):
    pair = ({"k": 1},)
    items = {"type": "array", "items": _open(), keyword: pair if keyword == "const" else [pair]}
    schema = _closed({"v": items}, ("v",))
    (value,) = _as_json({"v": pair})
    for provider in ("openai", "anthropic"):
        fixed, report = repair(schema, provider)
        assert _valid(json.loads(json.dumps(fixed)), value)
        assert report["manual_required"]


def _with_tuples(value: object) -> object:
    """A copy with a tuple for every list. ``json`` writes both as an array."""
    if isinstance(value, dict):
        return {key: _with_tuples(item) for key, item in value.items()}
    return tuple(map(_with_tuples, value)) if isinstance(value, list) else value


# Each one goes wrong, or is left for no reason, if lint or repair does not look into the
# tuple.
TUPLES = {
    "a tuple in type": {"type": ["object", "null"], "properties": {"a": STRING}},
    "a tuple in anyOf": _closed({"v": {"anyOf": [_open(), {"type": "null"}]}}),
    "a tuple in oneOf": _closed({"v": {"oneOf": [_open(), {"type": "null"}]}}),
    "a tuple in items": _closed({"v": {"type": "array", "items": [_open()]}}),
    "an empty tuple in required": _open({"a": STRING}),
    "a tuple as a value": _closed({"v": {"enum": [[1, 2], "a"]}, "w": {"const": [1]}}),
    "types that share nothing": {"allOf": [{"type": ["string"]}, {"type": "integer"}]},
    "a choice in allOf": {"allOf": [{"anyOf": [STRING]}, STRING]},
    "a tuple in allOf": {"allOf": [NOT_A], "$defs": {"A": {"minimum": 5}}},
    "a tuple in enum": _closed({"v": {**STRING, "enum": ["a", "b"]}}),
    "a tuple in required": _open({"a": STRING, "b": STRING}, ("a",)),
    "a tuple in prefixItems": _closed({"v": {**_PAIR, "prefixItems": [_open({"a": STRING})]}}),
}


@pytest.mark.parametrize("name", [*TUPLES, *CASES])
def test_a_tuple_in_a_schema_is_an_array(name):
    schema = TUPLES.get(name) or CASES[name][0]
    tupled = _with_tuples(schema)
    before = copy.deepcopy(tupled)
    for provider in PROVIDERS:
        assert lint(tupled, provider) == lint(schema, provider), provider
        assert repair(tupled, provider) == repair(schema, provider), provider
        assert tupled == before  # a tuple and a list are never equal


def test_repair_changes_a_copy_also_inside_a_tuple():
    inner = _open({"a": STRING})
    schema = _closed({"v": {"anyOf": (inner, {"type": "null"})}}, ("v",))
    before = copy.deepcopy(schema)
    fixed = repair(schema, "openai")[0]
    assert fixed["properties"]["v"]["anyOf"][0] == _closed({"a": STRING}, ("a",))
    assert schema == before and schema["properties"]["v"]["anyOf"][0] is inner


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
        "openai-all-properties-required @ #/properties/b": (
            "no value for 'b' could be worked out. Next: if it can have one, let it also be null "
            "and run repair again, or add 'b' to 'required' yourself. "
            "If it cannot, take it out of 'properties'"
        )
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
            "a value that only 'uniqueItems' ruled out now fits"
        ),
    }
    assert sorted(report["lossy_reasons"]) == sorted(report["lossy"])


@pytest.mark.parametrize(
    ("provider", "schema"),
    [
        ("anthropic", {"type": "array", "uniqueItems": False}),
        ("cohere", {**STRING, "minLength": 0}),
        ("cohere", {"type": "array", "minItems": 0}),
    ],
)
def test_dropping_a_constraint_that_checks_nothing_is_not_lossy(provider, schema):
    fixed, report = repair(_closed({"a": schema}, ("a",)), provider)
    assert fixed["properties"]["a"] == {"type": schema["type"]}
    assert len(report["auto_fixed"]) == 1
    assert report["lossy"] == [] and report["lossy_reasons"] == {}


def test_every_place_has_an_entry_of_its_own():
    """A name that reads like a path, and an object inside ``additionalProperties``."""
    schema = _open(
        {
            "a": _open({"b": STRING}),
            "a/properties/b": STRING,
            "k": _open(required=("x",), additionalProperties=_open(required=("y",))),
        }
    )
    fixed, report = repair(schema, "openai")
    assert set(report["auto_fixed"]) == {
        "openai-additional-properties-false @ #",
        "openai-additional-properties-false @ #/properties/a",
        "openai-all-properties-required @ #/properties/a",
        "openai-all-properties-required @ #/properties/a/properties/b",
        "openai-all-properties-required @ #/properties/a~1properties~1b",
    }
    assert set(report["manual_required"]) == {
        "openai-additional-properties-false @ #/properties/k",
        "openai-additional-properties-false @ #/properties/k/additionalProperties",
        "openai-all-properties-required @ #/properties/k",
    }
    assert fixed["required"] == ["a", "a/properties/b"]


_A = _open({"a": STRING}, ("a",))
_B = _open({"b": STRING}, ("b",))
_AB = _open({"a": STRING, "b": STRING}, ("a", "b"))
_PATTERN = {**STRING, "pattern": "^a"}
_ITEMS = {"type": "array", "items": _open(), "minItems": 2}
# (what the line has to say, the schema, the schema after the step the line names)
STEPS = [
    (
        "repair changed nothing in this schema, because it cannot follow '$ref' to '#/x' at "
        "#/properties/v",
        {"$ref": "#/x"},
        {"$ref": "#/$defs/A"},
    ),
    ("used by 'oneOf' at #/properties/v", {"oneOf": [_A, _B]}, {"anyOf": [_A, _B]}),
    ("used by 'not' at #/properties/v", {"allOf": [{"not": _B}, _A]}, _A),
    ("used by 'if' at #/properties/v", {"if": _A, "then": _B}, {"anyOf": [_AB, _B]}),
    ("'allOf' at #/properties/v", {"allOf": [_A, _B]}, _AB),
    ("'anyOf' at #/properties/v", {**_A, "anyOf": [_B, _AB]}, {"anyOf": [_AB, _AB]}),
    ("'$ref' at #/properties/v", {**_B, "$ref": "#/$defs/A"}, _AB),
    ("know 'x-ui' at #/properties/v", {"$ref": "#/$defs/A", "x-ui": "card"}, {"$ref": "#/$defs/A"}),
    ("'patternProperties' at #/properties/v", {**_A, "patternProperties": {"^b$": STRING}}, _AB),
    ("'propertyNames' at #/properties/v", {**_A, "propertyNames": STRING}, _A),
    ("'dependentRequired' at #/properties/v", {**_A, "dependentRequired": {"a": ["b"]}}, _AB),
    ("'const' at #/properties/v", {"type": "object", "const": {"a": "x"}}, _A),
    ("'b' is required but not in", _open({"a": STRING}, ("a", "b")), _AB),
    ("'minProperties' is 2, and only 1", {**_A, "minProperties": 2}, {**_AB, "minProperties": 2}),
    (
        "'maxProperties' is 1, and requiring every property needs 2",
        _open({"a": STRING, "b": STRING}, maxProperties=1),
        _open({"a": STRING, "b": STRING}, maxProperties=2),
    ),
    ("'b' is 'int' in 'properties'", _open({"b": "int"}), _open({"b": INTEGER})),
    (
        "no value for 'b' could be worked out",
        _open({"b": _PATTERN}),
        _open({"b": {**_PATTERN, "type": ["string", "null"]}}),
    ),
    ("had to differ until this run took", {**_ITEMS, "uniqueItems": True}, _ITEMS),
    (
        "the '$ref' at #/properties/v/properties/x leads into the 'additionalProperties'",
        _into_replaced("#/properties/v/additionalProperties", STRING),
        _open({"x": {"$ref": "#/$defs/A"}}, ("x",), additionalProperties=STRING),
    ),
]


@pytest.mark.parametrize(("says", "schema", "after"), STEPS, ids=[says for says, *_ in STEPS])
def test_a_manual_line_names_the_place_and_a_step_that_works(says, schema, after):
    more = {"x": {"allOf": [_A]}, "$defs": {"A": _A}}
    reasons = repair(_closed({"v": schema}, ("v",), **more), "openai")[1]["manual_reasons"]
    assert any(says in reason and " Next: " in reason for reason in reasons.values()), reasons
    report = repair(_closed({"v": after}, ("v",), **more), "openai")[1]
    assert report["manual_reasons"] == {}


def test_repair_can_remove_the_place_a_reason_is_about():
    """Closing the root removes the array whose items had to differ."""
    items = {**_ITEMS, "items": {"$ref": "#/$defs/A"}, "uniqueItems": True}
    schema = _open(
        {"b": {"type": "array", "uniqueItems": True}},
        ("b",),
        additionalProperties=items,
        **{"$defs": {"A": _open()}},
    )
    fixed, report = repair(schema, "openai")
    assert fixed["additionalProperties"] is False
    assert list(report["manual_reasons"]) == ["openai-additional-properties-false @ #/$defs/A"]


def test_every_rule_without_an_automatic_fix_has_a_step():
    rules = [
        (provider, rule)
        for provider in PROVIDERS
        for rule in load_rule_pack(provider)["rules"]
        if rule["severity"] == "error" and rule["auto_repair"] == "manual"
    ]
    assert len(rules) > 20
    for provider, rule in rules:
        finding = Finding(
            provider, rule["id"], rule["kind"], "#/a", "#/a", rule.get("keyword", "allOf"), ""
        )
        assert "change this yourself" not in Safety({}).why_not(finding, {}), rule["id"]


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
    # Places repair does not read, and one that closing the root removes.
    "#/x", "#/components/schemas/U", "#/additionalProperties/$defs/D",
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
    if rng.random() < 0.1:
        root = {"$ref": rng.choice(["#/x", "#/components/schemas/U"])}
    root["$defs"] = {
        "X": rng.choice(_SCALARS) if rng.random() < 0.2 else _random_object(rng, 2),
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
    if '"#/additionalProperties/$defs/D"' in text:
        extra = root.get("additionalProperties")
        extra = extra if isinstance(extra, dict) else rng.choice([{}, STRING, {"type": "object"}])
        root["additionalProperties"] = {**extra, "$defs": {"D": rng.choice([True, {}, STRING])}}
    x, y = {"$ref": "#/$defs/X"}, {"$ref": "#/$defs/Y"}
    unread = [{"not": x}, {"not": y}, {"allOf": [x, y]}, {"oneOf": [x, y]}, {"items": x}]
    if '"#/x"' in text:
        root["x"] = rng.choice(unread)
    if '"#/components/schemas/U"' in text:
        root["components"] = {"schemas": {"U": rng.choice(unread)}}
    if rng.random() < 0.1:
        # Any place at all, also one that repair changes or that is not a schema.
        places = [pointer for pointer, _node in _places(root).values()]
        root["properties"] = {**root.get("properties", {}), "z": {"$ref": rng.choice(places)}}
    return root


def _target(schema: dict, root: dict) -> object:
    """What the ``$ref`` of ``schema`` leads to."""
    ref = schema.get("$ref")
    if not isinstance(ref, str):
        return None
    ref = {"#why": "#/$defs/Y", _ELSEWHERE: "#/$defs/X"}.get(ref, ref)
    found = root
    for key in ref.partition("#")[2].split("/")[1:]:
        found = found[int(key) if isinstance(found, list) else key]
    return found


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
    todo = list(validator.iter_errors(value))
    while todo:
        error = todo.pop()
        todo += error.context
        if error.validator == "unevaluatedProperties" and error.validator_value is not False:
            # jsonschema does not say why, so ask again for each of the values.
            below = validator.evolve(schema=error.validator_value)
            for item in error.instance.values():
                todo += below.iter_errors(item)
        elif not error.context:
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
            words = "a key that is not in properties"
            needed = [(f"-additional-properties-false @ {pointer}", words)]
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
