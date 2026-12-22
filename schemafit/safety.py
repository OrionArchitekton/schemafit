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

This keeps at least one value, not every value: one that leaves out a property which
is now required no longer fits.

Nothing is searched for or timed. An example is worked out from the keywords alone, in
steps that end when they add nothing new. What that cannot settle counts as not shown:
a ``pattern``, two or more items with ``uniqueItems``, an integer when neither 0 nor a
whole number next to a bound fits, and keywords this module does not know.

The last two kinds of change need the object to be the only description of its value, because
another schema may ask for exactly what this one no longer allows.
"""

from __future__ import annotations

import math

from .linter import required_names
from .model import Finding
from .refs import DEFS_KEYS, anchors_of, in_place, local_target, recursive_refs, uses
from .walk import escape, resolve_pointer, walk

# Keywords that say something more about the value the schema beside them describes.
_COMBINING = {
    "$ref", "$dynamicRef", "$recursiveRef", "allOf", "anyOf", "oneOf", "not", "if", "then",
    "else", "dependentSchemas", "dependentRequired", "dependencies", "patternProperties",
    "propertyNames", "contains",
}  # fmt: skip
# A union, ``$ref`` or one-member ``allOf`` with only these beside it is the one
# description of its value.
_NEUTRAL = {
    "type", "title", "description", "default", "example", "examples", "deprecated",
    "discriminator", "nullable", "readOnly", "writeOnly",
    "$comment", "$schema", "$id", "$anchor", *DEFS_KEYS,
}  # fmt: skip
_BOUNDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
# Keywords ``_types_with_an_example`` can check. Any other one means: not shown.
_CHECKED = {
    *_BOUNDS, "multipleOf", "minLength", "maxLength", "pattern", "format",
    "items", "prefixItems", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "additionalProperties", "minProperties", "maxProperties",
}  # fmt: skip
_TYPES = frozenset({"null", "boolean", "integer", "number", "string", "array", "object"})


def _type_of(value: object) -> str:
    """The JSON type of a value. A number without a fraction is an ``integer``."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "integer" if value == value // 1 else "number"
    return {str: "string", list: "array"}.get(type(value), "object")


def _constants(node: dict) -> list:
    """The values ``const`` and ``enum`` allow."""
    listed = node.get("enum")
    values = list(listed) if isinstance(listed, list) else []
    return [*values, node["const"]] if "const" in node else values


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


class Safety:
    """What can be shown about one schema document.

    ``before`` is the same document before a constraint was dropped. Dropping one
    must not make a value look possible that never was, so what values can be is
    taken from there.
    """

    def __init__(self, root: object, before: Safety | None = None) -> None:
        self._root = root
        nodes = list(walk(root))
        self._nodes = {pointer: node for pointer, node, _ctx in nodes}
        anchors = anchors_of(nodes)
        # A nested ``$id`` changes what the references below it are relative to.
        rebased = any("$id" in node for pointer, node in self._nodes.items() if pointer != "#")
        # Where each reference leads, or None if that cannot be told.
        self._targets: dict[str, str | None] = {}
        for pointer, node in self._nodes.items():
            if node.keys() & {"$ref", "$dynamicRef", "$recursiveRef"}:
                target = local_target(node.get("$ref"), anchors)
                known = target is not None and (
                    target in self._nodes or isinstance(resolve_pointer(root, target), bool)
                )
                dynamic = "$dynamicRef" in node or "$recursiveRef" in node
                self._targets[pointer] = target if known and not dynamic and not rebased else None

        # Where a looser part makes the whole stricter.
        self._inverted = self._reached_from(
            f"{pointer}/{key}"
            for pointer, node in self._nodes.items()
            for key in ("not", "if", "oneOf", "contains")
            if key in node
        )
        # Where something else may describe the same value.
        described, starts = set(), []
        for pointer, node in self._nodes.items():
            combining = node.keys() & _COMBINING
            if any(isinstance(value, dict | list) for value in _constants(node)):
                combining = {*combining, "const"}
            if combining:
                described.add(pointer)
                members = node.get("allOf")
                alone = combining in ({"$ref"}, {"anyOf"}) or (
                    combining == {"allOf"} and isinstance(members, list) and len(members) == 1
                )
                if not alone or node.keys() - _NEUTRAL - combining:
                    starts.append(pointer)
        self._shared = described | self._reached_from(starts)

        if before is not None:
            self._compared, self._examples = before._compared, before._examples
            return
        # Items that must differ from each other: closing them can make them equal.
        self._compared = self._reached_from(
            f"{pointer}/{key}"
            for pointer, node in self._nodes.items()
            for key in ("items", "prefixItems", "additionalItems", "unevaluatedItems")
            if node.get("uniqueItems") and node.get("minItems", 0) not in (0, 1)
        )
        # A reference that leads straight back to itself has no defined meaning.
        self._examples = {} if recursive_refs(nodes, in_place) else self._find_examples()

    def why_not(self, finding: Finding, node: dict) -> str | None:
        """Why the automatic fix for ``finding`` is not shown to be safe, or ``None``."""
        strategy, pointer = finding.auto_repair, finding.node_pointer
        if strategy == "manual":
            return "this rule has no automatic fix"
        if pointer in self._inverted:
            return "it is under not, if, oneOf or contains, where a looser part can reject more"
        if strategy == "strip":
            return None
        if pointer in self._shared:
            return "another keyword or schema describes the same value"
        if pointer in self._compared:
            return "it is under uniqueItems, and items that differ now could become equal"
        names, properties = required_names(node), node.get("properties", {})
        if names is None or not isinstance(properties, dict):
            return "properties or required is malformed"
        if strategy == "set_false":
            return self._why_not_close(pointer, node, names, properties)
        name = finding.json_pointer.removeprefix(f"{pointer}/properties/")
        return self._why_not_require(pointer, node, name, names, properties)

    def _why_not_close(
        self, pointer: str, node: dict, names: list[str], properties: dict
    ) -> str | None:
        unlisted = [name for name in names if name not in properties]
        if unlisted:
            return f"required names {unlisted[0]!r}, which is not in properties"
        if "minProperties" in node:
            sure = sum(
                name in names or self._has_example(pointer, name, schema)
                for name, schema in properties.items()
            )
            if type(node["minProperties"]) is not int or node["minProperties"] > sure:
                return "minProperties may need more than the listed properties"
        replaced = f"{pointer}/additionalProperties"
        if "additionalProperties" in node and any(
            target is None or uses(replaced, target)
            for source, target in self._targets.items()
            if not uses(replaced, source)
        ):
            return "a reference leads, or may lead, to the additionalProperties it replaces"
        return None

    def _why_not_require(
        self, pointer: str, node: dict, name: str, names: list[str], properties: dict
    ) -> str | None:
        most = node.get("maxProperties", math.inf)
        if isinstance(most, bool) or not isinstance(most, int | float):
            return "maxProperties is malformed"
        if len({*names, *properties}) > most:
            return "maxProperties may not leave room for it"
        if not self._has_example(pointer, name, properties[name]):
            return "no value for it could be worked out"
        return None

    def _has_example(self, pointer: str, name: str, schema: object) -> bool:
        return bool(self._types_at(schema, f"{pointer}/properties/{escape(name)}", self._examples))

    def _reached_from(self, starts) -> set[str]:
        """Pointers of every subschema ``starts`` apply, inside them or through references."""
        reached: set[str] = set()
        todo = list(starts)
        for start in todo:  # grows while it runs
            if start in reached:
                continue
            for pointer in self._nodes:
                if pointer not in reached and uses(start, pointer):
                    reached.add(pointer)
                    if pointer in self._targets:
                        target = self._targets[pointer]
                        if target is None:
                            return set(self._nodes)  # it may lead anywhere
                        todo.append(target)
        return reached

    def _find_examples(self) -> dict[str, frozenset[str]]:
        """The JSON types each subschema is shown to have an example of.

        An example has every listed property and no other, so closing objects and
        requiring properties never invalidates it. Starts from nothing and only adds
        what follows, so a schema that needs itself never gets an example.
        """
        examples: dict[str, frozenset[str]] = {}
        order, grew = list(self._nodes.items()), True
        while grew:
            grew = False
            order.reverse()  # children mostly come after their parents
            for pointer, node in order:
                found = self._types_with_an_example(pointer, node, examples)
                if found != examples.get(pointer, frozenset()):
                    examples[pointer], grew = found, True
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
            target = self._targets[pointer]
            if target is not None:
                found |= self._types_at(resolve_pointer(self._root, target), target, examples)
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

    @staticmethod
    def _has_array(node: dict, at) -> bool:
        size, first = node.get("minItems", 0), node.get("prefixItems", [])
        if type(size) is not int or not _in_range(node, max(size, 0), "minItems", "maxItems"):
            return False
        if size <= 0:
            return True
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
