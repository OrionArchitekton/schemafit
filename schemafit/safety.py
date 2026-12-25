"""Decide whether ``repair`` may make a change.

One rule: a change is safe only if a value the schema accepts today can be shown
to still fit afterwards. If that cannot be shown, ``why_not`` says why, and the
place is left for a person.

There are three kinds of change:

* Dropping a constraint only lets more values in. That is safe, except where a
  looser part makes the whole stricter: under ``not``, ``if``, ``oneOf`` and
  ``contains``.
* Closing an object is safe if the value still fits without its unlisted keys.
* Requiring a property is safe if an example for it can be worked out.

If a reference leads to a place :mod:`.walk` does not read, nothing can be shown for the
whole schema: what stands there may use any part of it.

This keeps at least one value, not every value: one that leaves out a property which
is now required no longer fits.

Nothing is searched for or timed. An example is worked out from the keywords alone, in
steps that end when they add nothing new. What that cannot settle counts as not shown:
a ``pattern``, two or more items with ``uniqueItems``, an integer when neither 0 nor a
whole number next to a bound fits, and keywords this module does not know.

Every schema is read as draft 2020-12. If ``$schema`` names an older one, no example is
worked out from array keywords that it reads differently. Nothing is changed in a schema
that is not in one known draft: if a ``$schema``, at the root or below it, is not the
address of one, or names another draft than the root.

The last two kinds of change need the object to be the only description of its value, because
another schema may ask for exactly what this one no longer allows.
"""

from __future__ import annotations

import math
import re
from functools import cached_property

from .linter import required_names
from .model import Finding
from .refs import (
    DEFS_KEYS,
    anchors_of,
    in_place,
    inside,
    local_target,
    parts_of,
    recursive_refs,
    targets_first,
)
from .walk import escape, unescape, walk

# Keywords that say something more about the value the schema beside them describes, with
# what a person can do about each.
_PER_CASE = "use 'anyOf' with one complete schema per case instead of {!r}"
_STEPS = {
    "not": "rewrite the schema without 'not'",
    "if": _PER_CASE.format("if"),
    "then": _PER_CASE.format("then"),
    "else": _PER_CASE.format("else"),
    "dependentSchemas": _PER_CASE.format("dependentSchemas"),
    "dependentRequired": _PER_CASE.format("dependentRequired"),
    "dependencies": _PER_CASE.format("dependencies"),
    "oneOf": "change 'oneOf' to 'anyOf' (a value may then fit more than one branch)",
    "allOf": "merge the parts of 'allOf' and the keywords beside it into one schema",
    "anyOf": "move the keywords beside 'anyOf' into each of its branches",
    "$ref": "replace '$ref' by a copy of its target, merged with the keywords beside it",
    "patternProperties": "list the names in properties instead of 'patternProperties'",
    "propertyNames": "take 'propertyNames' out",
    "contains": "take 'contains' out",
    "const": "describe objects and arrays by their properties and items instead of 'const'",
    "enum": "describe objects and arrays by their properties and items instead of 'enum'",
}
# What a person can do about a rule that has no automatic fix, if its keyword does not say.
_STEPS_BY_KIND = {
    "root_must_be_object": "put this schema in a property of a root object",
    "external_ref": "copy the target into $defs and point the reference there",
    "recursive_ref": "replace the loop by a fixed number of levels",
    "allof_type_conflict": "make the types in 'allOf' agree",
    "required_must_be_names": "make 'required' a list of names, on the object that has them",
    "object_min_one_required": "list a property in 'properties' and name it in 'required'",
}
# What goes wrong when a part of these becomes looser (first) or stricter (second).
_SWITCH = "a change here can switch which branch applies"
_INVERTING = {
    "not": ("a looser schema there refuses more", "a stricter schema there refuses less"),
    "if": (_SWITCH, _SWITCH),
    "oneOf": (
        "a looser branch can make a value fit two branches, which 'oneOf' refuses",
        "this can make two branches alike, and 'oneOf' refuses a value that fits both",
    ),
    "contains": (
        "a looser one can make more items count than 'maxContains' allows",
        "a stricter one can leave too few items that count",
    ),
}
# A union, ``$ref`` or one-member ``allOf`` with only these beside it is the one
# description of its value.
_NEUTRAL = {
    "type", "title", "description", "default", "example", "examples", "deprecated",
    "discriminator", "nullable", "readOnly", "writeOnly",
    "$comment", "$schema", "$id", "id", "$anchor", *DEFS_KEYS,
}  # fmt: skip
_BOUNDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
# Keywords ``_types_with_an_example`` can check. Any other one means: not shown.
_CHECKED = {
    *_BOUNDS, "multipleOf", "minLength", "maxLength", "pattern", "format",
    "items", "prefixItems", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "additionalProperties", "minProperties", "maxProperties",
}  # fmt: skip
# The addresses that name a draft ``repair`` knows. Draft-03 has keywords it does not read.
_DRAFTS = re.compile(
    r"https?://json-schema\.org/(draft(?:-0[467]|/2019-09|/2020-12))/schema#?"
)
_THIS_DRAFT = "draft/2020-12"
# Where a restriction comes from: the keyword, and the pointer of the schema that has it.
_Origin = tuple[str, str]
_TYPES = frozenset({"null", "boolean", "integer", "number", "string", "array", "object"})
_JSON_TYPES = (  # in this order, because ``bool`` is a kind of ``int``
    (bool, "boolean"), (int, "integer"), (float, "number"), (str, "string"),
    ((list, tuple), "array"), (dict, "object"),
)  # fmt: skip


def _type_of(value: object) -> str | None:
    """The type that ``value`` has once it is written as JSON, or ``None`` if it has none.

    ``json`` writes a member of an ``IntEnum`` as a number, and a tuple as an array. ``1.0``
    is a ``number``: in draft-04 it is not an integer.
    """
    if value is None:
        return "null"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return next((name for kind, name in _JSON_TYPES if isinstance(value, kind)), None)


def _draft_of(node: dict, default: str | None) -> str | None:
    """The draft that ``$schema`` names, or ``None`` if repair does not know that name."""
    if "$schema" not in node:
        return default
    name = node["$schema"]
    known = _DRAFTS.fullmatch(name) if isinstance(name, str) else None
    return known[1] if known else None


def _constants(node: dict) -> list:
    """The values ``const`` and ``enum`` allow."""
    listed = node.get("enum")
    values = list(listed) if isinstance(listed, list) else []
    return [*values, node["const"]] if "const" in node else values


def _allows_a_container(node: dict, key: str) -> bool:
    """True if ``const`` or ``enum`` (``key``) names an object or an array, or may do so."""
    kinds = {_type_of(value) for value in _constants({key: node[key]})}
    return not kinds.isdisjoint({"object", "array", None})


def _in_range(node: dict, count: int, least: str, most: str) -> bool:
    """True if ``count`` satisfies a pair of length keywords, and both are readable."""
    limits = (node.get(least, 0), node.get(most, count))
    return all(type(x) is int for x in limits) and limits[0] <= count <= limits[1]


def _has_string(node: dict) -> bool:
    if "pattern" in node:
        return False  # it may match nothing
    if "format" in node:
        return not node.keys() & {"minLength", "maxLength"}
    least = node.get("minLength", 0)
    return type(least) is int and _in_range(node, max(least, 0), "minLength", "maxLength")


def _has_integer(node: dict) -> bool:
    bounds = [node[key] for key in _BOUNDS if key in node]
    step = node.get("multipleOf", 1)
    for number in (*bounds, step):
        if isinstance(number, bool) or not isinstance(number, int | float):
            return False
        if isinstance(number, float) and not math.isfinite(number):
            return False
    near = {0, *(math.floor(bound) + shift for bound in bounds for shift in (-1, 0, 1))}
    return step > 0 and any(
        node.get("minimum", n) <= n <= node.get("maximum", n)
        and ("exclusiveMinimum" not in node or n > node["exclusiveMinimum"])
        and ("exclusiveMaximum" not in node or n < node["exclusiveMaximum"])
        and (n == 0 or (isinstance(step, int) and n % step == 0))
        for n in near
    )


def _array_keyword_that_changed(node: dict) -> str | None:
    """A keyword of ``node`` that drafts before 2020-12 read differently, or ``None``."""
    if "prefixItems" in node:
        return "prefixItems"
    return "items" if isinstance(node.get("items"), list) else None


def _next(why: str, step: str) -> str:
    return f"{why}. Next: {step}, then run repair again"


class Safety:
    """What can be shown about one schema document.

    ``before`` is the same document before a constraint was dropped. Dropping one
    must not make a value look possible that never was, so what values can be is
    taken from there.
    """

    def __init__(self, root: object, before: Safety | None = None) -> None:
        nodes = list(walk(root))
        self._nodes = {pointer: node for pointer, node, _ctx in nodes}
        draft = _draft_of(self._nodes.get("#", {}), _THIS_DRAFT)
        # True if this draft reads an array in the schema differently.
        self._older_arrays = draft != _THIS_DRAFT and any(
            _array_keyword_that_changed(node) for node in self._nodes.values()
        )
        # Set if nothing can be shown to be safe, whatever the place.
        self._unread = self._why_not_one_draft(draft)
        if self._unread:
            return
        anchors = anchors_of(nodes)
        self._targets: dict[str, str] = {}
        # A reference can lead to a place ``walk`` does not read. What stands there can use
        # any other place, in any way.
        for pointer, node in self._nodes.items():
            for key in ("$ref", "$dynamicRef", "$recursiveRef"):
                if key not in node:
                    continue
                target = local_target(node[key], anchors) if key == "$ref" else None
                if target in self._nodes:
                    self._targets[pointer] = target
                    continue
                self._unread = _next(
                    f"repair changed nothing in this schema, because it cannot follow {key!r} "
                    f"to {node[key]!r} at {pointer}, and what stands there may use any part",
                    "put its target in $defs as an object and point a '$ref' there",
                )
        # A nested ``$id`` changes what the references below it are relative to.
        # Up to draft-04 it is called ``id``. Later that is a name like any other.
        for pointer, node in self._nodes.items():
            for key in ("$id", "id") if draft == "draft-04" else ("$id",):
                if key in node and pointer != "#" and self._targets:
                    self._unread = _next(
                        f"repair changed nothing in this schema, because {key!r} at {pointer} "
                        "can change where references lead",
                        f"take {key!r} out",
                    )
        if self._unread:
            return

        self._parts = parts_of(self._nodes)
        self._inverted = self._reached_from(
            {
                f"{pointer}/{key}": (key, pointer)
                for pointer, node in self._nodes.items()
                for key in _INVERTING
                if key in node
            }
        )
        # Where something else may describe the same value.
        described: dict[str, _Origin] = {}
        starts: dict[str, _Origin] = {}
        for pointer, node in self._nodes.items():
            combining = [key for key in _STEPS if key in node]
            for key in ("const", "enum"):
                if key in combining and not _allows_a_container(node, key):
                    combining.remove(key)
            if combining:
                described[pointer] = (combining[0], pointer)
                members = node.get("allOf")
                alone = combining in (["$ref"], ["anyOf"]) or (
                    combining == ["allOf"] and isinstance(members, list) and len(members) == 1
                )
                others = node.keys() - _NEUTRAL - {*combining}
                if alone and others and not others & _CHECKED:
                    starts[pointer] = (min(others), pointer)
                elif not alone or others:
                    starts[pointer] = described[pointer]
        self._shared = {**self._reached_from(starts), **described}

        if before is not None:
            self._compared, self._examples = before._compared, before._examples
            return
        # Items that must differ from each other: a change can make them equal.
        self._compared = self._reached_from(
            {
                f"{pointer}/{key}": ("uniqueItems", pointer)
                for pointer, node in self._nodes.items()
                for key in ("items", "prefixItems", "additionalItems", "unevaluatedItems")
                if node.get("uniqueItems") and node.get("minItems", 0) not in (0, 1)
            }
        )
        # A reference that leads straight back to itself has no defined meaning.
        self._examples = {} if recursive_refs(nodes, in_place) else self._find_examples()

    def why_not(self, finding: Finding, node: dict) -> str | None:
        """Why ``repair`` leaves ``finding`` to a person, and what to do, or ``None``."""
        strategy, pointer = finding.auto_repair, finding.node_pointer
        if strategy == "manual":
            step = _STEPS.get(finding.keyword, "change this yourself")
            step = _STEPS_BY_KIND.get(finding.kind, step)
            if pointer == "#" and finding.kind == "forbidden_keyword_in_context":
                step = "put this union in a property of a root object"
            return _next("there is no automatic fix for this rule", step)
        if self._unread:
            return self._unread
        if pointer in self._inverted:
            key, at = self._inverted[pointer]
            harm = _INVERTING[key][strategy != "strip"]
            return _next(f"this is used by {key!r} at {at}, and {harm}", _STEPS[key])
        if strategy == "strip":
            return None
        if pointer in self._shared:
            key, at = self._shared[pointer]
            if key not in _STEPS:
                why = f"repair does not know {key!r} at {at}, which may say more about this value"
                return _next(why, f"take {key!r} out")
            why = f"{key!r} at {at} describes this value too, and a change here can contradict it"
            return _next(why, _STEPS[key])
        if pointer in self._compared:
            at = self._compared[pointer][1]
            if "uniqueItems" in self._nodes.get(at, {}):
                why = f"the items at {at} have to differ, and a change here can make them equal"
                return _next(why, "take 'uniqueItems' out")
            return (
                f"the items at {at} had to differ until this run took that check out, and a "
                "change here can make them equal. Next: run repair again if equal items are fine"
            )
        names, properties = required_names(node), node.get("properties", {})
        if names is None or not isinstance(properties, dict):
            why = "'properties' or 'required' is malformed"
            return _next(why, "make 'properties' an object and 'required' a list of names")
        if strategy == "set_false":
            return self._why_not_close(pointer, node, names, properties)
        name = unescape(finding.json_pointer.rpartition("/")[2])
        return self._why_not_require(pointer, node, name, names, properties)

    def _why_not_one_draft(self, root: str | None) -> str | None:
        """Why the schema is not all in one draft that repair knows, or ``None`` if it is."""
        for pointer, node in self._nodes.items():
            draft = _draft_of(node, root)
            if draft is None:
                return _next(
                    f"repair changed nothing in this schema, because '$schema' at {pointer} is "
                    f"{node['$schema']!r}, which is not a draft that repair knows",
                    "if the schema is written for draft-04, draft-06, draft-07, 2019-09 or "
                    "2020-12, put the address of that draft there, for example "
                    "'https://json-schema.org/draft/2020-12/schema'",
                )
            if draft != root:
                names = [name.replace("/", " ") for name in (draft, root)]
                return _next(
                    f"repair changed nothing in this schema, because '$schema' at {pointer} "
                    f"names {names[0]}, and the root is read as {names[1]}",
                    "write all of it for one draft and name that one in '$schema' at the root",
                )
        return None

    def _why_not_close(
        self, pointer: str, node: dict, names: list[str], properties: dict
    ) -> str | None:
        unlisted = [name for name in names if name not in properties]
        if unlisted:
            name = unlisted[0]
            return _next(
                f"{name!r} is required but not in 'properties', so closing this object would "
                "rule it out",
                f"add {name!r} to 'properties' or take it out of 'required'",
            )
        if "minProperties" in node:
            sure = sum(
                name in names or self._has_example(pointer, name, schema)
                for name, schema in properties.items()
            )
            least = node["minProperties"]
            if type(least) is not int or least > sure:
                return _next(
                    f"'minProperties' is {least!r}, and only {sure} of the listed properties "
                    "can be shown to have a value",
                    "list more properties or lower 'minProperties'",
                )
        replaced = f"{pointer}/additionalProperties"
        if "additionalProperties" in node:
            for source, target in self._targets.items():
                if inside(replaced, target) and not inside(replaced, source):
                    return _next(
                        f"the '$ref' at {source} leads into the 'additionalProperties' that "
                        "closing this object removes",
                        "move the target of that '$ref' into $defs at the root",
                    )
        return None

    def _why_not_require(
        self, pointer: str, node: dict, name: str, names: list[str], properties: dict
    ) -> str | None:
        most = node.get("maxProperties", math.inf)
        need = len({*names, *properties})
        if isinstance(most, bool) or not isinstance(most, int | float) or need > most:
            return _next(
                f"'maxProperties' is {most!r}, and requiring every property needs {need}",
                "raise 'maxProperties' or take properties out",
            )
        if not isinstance(properties[name], dict | bool):
            return _next(
                f"{name!r} is {properties[name]!r} in 'properties', which is not a schema",
                "write it as one, for example {'type': 'string'}",
            )
        if not self._has_example(pointer, name, properties[name]):
            at = self._first_older_array.get(f"{pointer}/properties/{escape(name)}")
            if at is not None:
                key = _array_keyword_that_changed(self._nodes[at])
                return _next(
                    f"{key!r} at {at} is read differently in the draft that '$schema' names, "
                    "and repair reads every schema as draft 2020-12",
                    "write that array for draft 2020-12 and name that draft in '$schema'",
                )
            return (
                f"no value for {name!r} could be worked out. Next: if it can have one, let it "
                f"also be null and run repair again, or add {name!r} to 'required' yourself. "
                "If it cannot, take it out of 'properties'"
            )
        return None

    def _has_example(self, pointer: str, name: str, schema: object) -> bool:
        return bool(self._types_at(schema, f"{pointer}/properties/{escape(name)}", self._examples))

    @cached_property
    def _first_older_array(self) -> dict[str, str]:
        """For each place that leads to one, an array without an example that the draft of
        this schema reads differently: over the fewest references, then the first in order.

        Goes back from these arrays, one reference further each time.
        """
        if not self._older_arrays:
            return {}
        order = {pointer: i for i, pointer in enumerate(self._nodes)}
        part_of = {part: outer for outer in self._nodes for part in self._parts.get(outer, ())}
        led_from: dict[str, list[str]] = {}
        for pointer, target in self._targets.items():
            led_from.setdefault(target, []).append(pointer)

        first: dict[str, str] = {}
        found = {
            pointer: pointer
            for pointer, node in self._nodes.items()
            if _array_keyword_that_changed(node) and "array" not in self._examples.get(pointer, ())
        }
        while found:
            new: list[str] = []
            for pointer in sorted(found, key=order.__getitem__):
                at: str | None = pointer
                while at is not None and at not in first:
                    first[at] = found[pointer]
                    new.append(at)
                    at = part_of.get(at)
            found = {at: first[target] for target in new for at in led_from.get(target, ())}
        return first

    def _reached_from(self, starts: dict[str, _Origin]) -> dict[str, _Origin]:
        """Every subschema ``starts`` apply, inside them or through references.

        Looks at no place twice, and only at what a start leads to.
        """
        reached: dict[str, _Origin] = {}
        todo = list(starts.items())
        for start, origin in todo:  # grows while it runs
            inside_it = [start]
            while inside_it:
                pointer = inside_it.pop()
                if pointer in reached:
                    continue  # and so is all that is in it
                if pointer in self._nodes:  # not so for a list, such as ``oneOf``
                    reached[pointer] = origin
                    if pointer in self._targets:
                        todo.append((self._targets[pointer], origin))
                inside_it += reversed(self._parts.get(pointer, ()))
        return reached

    def _find_examples(self) -> dict[str, frozenset[str]]:
        """The JSON types each subschema is shown to have an example of.

        An example has every listed property and no other, so closing objects and
        requiring properties never invalidates it. Starts from nothing and only adds
        what follows, so a schema that needs itself never gets an example. What follows
        does not depend on the order. Going from the last target back, only a loop makes it
        necessary to look at a place again.
        """
        leads_to = {pointer: [*self._parts.get(pointer, ())] for pointer in self._nodes}
        for pointer, target in self._targets.items():
            leads_to[pointer].append(target)
        needed_by: dict[str, list[str]] = {pointer: [] for pointer in self._nodes}
        for pointer, places in leads_to.items():
            for place in places:
                needed_by[place].append(pointer)

        examples: dict[str, frozenset[str]] = {}
        todo = dict.fromkeys(reversed(targets_first(leads_to)))
        while todo:
            pointer, _ = todo.popitem()
            found = self._types_with_an_example(pointer, self._nodes[pointer], examples)
            if found != examples.get(pointer, frozenset()):
                examples[pointer] = found
                todo.update(dict.fromkeys(needed_by[pointer]))
        return examples

    def _types_at(
        self, schema: object, pointer: str, examples: dict[str, frozenset[str]]
    ) -> frozenset[str]:
        if schema is True:
            return _TYPES
        return examples.get(pointer, frozenset()) if isinstance(schema, dict) else frozenset()

    def _types_with_an_example(
        self, pointer: str, node: dict, examples: dict[str, frozenset[str]]
    ) -> frozenset[str]:
        allowed = node.get("type", list(_TYPES))
        allowed = allowed if isinstance(allowed, list) else [allowed]
        allowed = {name for name in allowed if isinstance(name, str)}
        if "number" in allowed:
            allowed.add("integer")

        def at(schema: object, path: str) -> frozenset[str]:
            return self._types_at(schema, f"{pointer}/{path}", examples)

        found: set[str] = set()
        keywords = node.keys() - _NEUTRAL
        if keywords == {"$ref"}:
            found |= examples.get(self._targets[pointer], frozenset())
        elif keywords in ({"anyOf"}, {"allOf"}):
            (key,) = keywords
            members = node[key] if isinstance(node[key], list) else []
            if key == "anyOf" or len(members) == 1:
                found.update(*(at(member, f"{key}/{i}") for i, member in enumerate(members)))
        elif keywords in ({"enum"}, {"const"}):
            found.update(map(_type_of, _constants(node)))
        elif keywords <= _CHECKED:
            found = {"null", "boolean"}
            if _has_string(node):
                found.add("string")
            if _has_integer(node):
                found.add("integer")
            if self._has_array(node, at):
                found.add("array")
            if self._has_object(node, at):
                found.add("object")
        return frozenset(found & allowed)

    def _has_array(self, node: dict, at) -> bool:
        size, first = node.get("minItems", 0), node.get("prefixItems", [])
        if type(size) is not int or not _in_range(node, max(size, 0), "minItems", "maxItems"):
            return False
        if size <= 0:
            return True
        if self._older_arrays and _array_keyword_that_changed(node):
            return False
        if not isinstance(first, list) or (size > 1 and node.get("uniqueItems", False)):
            return False
        fits = all(at(schema, f"prefixItems/{i}") for i, schema in enumerate(first[:size]))
        return fits and bool(size <= len(first) or at(node.get("items", True), "items"))

    @staticmethod
    def _has_object(node: dict, at) -> bool:
        names, properties = required_names(node), node.get("properties", {})
        return (
            names is not None
            and isinstance(properties, dict)
            and all(name in properties for name in names)
            and _in_range(node, len(properties), "minProperties", "maxProperties")
            and all(at(s, f"properties/{escape(name)}") for name, s in properties.items())
        )
