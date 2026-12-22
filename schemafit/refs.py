"""Reason about ``$ref`` targets, and about which subschemas share a value.

Works on the pointers ``walk`` yields and never fetches anything. References to
``#``, ``#/...`` and a named ``$anchor`` are followed; one that points nowhere is
ignored rather than guessed at.
"""

from __future__ import annotations

from urllib.parse import unquote

_DEFS_KEYS = ("$defs", "definitions")
# Keywords whose children are keyed by a user-chosen name, not by a keyword.
_NAMED_CHILD_KEYS = (
    *_DEFS_KEYS, "properties", "patternProperties", "dependentSchemas", "dependencies",
)


# Keywords that apply another schema to a value the schema beside them also describes.
_COMBINING = (
    "$ref", "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
    "dependentSchemas", "dependencies", "patternProperties", "contains",
)
# A union, ``$ref`` or one-member ``allOf`` with only these beside it is the one
# description of its value.
_NEUTRAL = {
    "type", "title", "description", "default", "example", "examples", "deprecated",
    "discriminator", "nullable", "readOnly", "writeOnly",
    "$comment", "$schema", "$id", "$anchor", *_DEFS_KEYS,
}


def is_external_ref(ref: object) -> bool:
    """True if ``ref`` points outside this schema document."""
    return isinstance(ref, str) and not ref.startswith("#")


def _in_defs(pointer: str) -> bool:
    """True if ``pointer`` passes through a definitions block.

    A property that is merely *named* ``definitions`` does not count.
    """
    tokens = iter(pointer.split("/")[1:])
    for token in tokens:
        if token in _DEFS_KEYS:
            return True
        if token in _NAMED_CHILD_KEYS:
            next(tokens, None)  # skip the user-chosen name
    return False


def _uses(outer: str, inner: str) -> bool:
    """True if validating ``outer`` directly applies the subschema at ``inner``.

    Definitions nested under ``outer`` only apply once something refers to them.
    """
    if inner == outer:
        return True
    return inner.startswith(outer + "/") and not _in_defs(inner[len(outer) :])


def _local_target(ref: object, anchors: dict[str, str]) -> str | None:
    """The JSON Pointer a local ``$ref`` leads to, or ``None`` if it is not one."""
    if not isinstance(ref, str):
        return None
    ref = anchors.get(ref, ref)
    return unquote(ref) if ref == "#" or ref.startswith("#/") else None


def _anchors(nodes: list[tuple[str, dict, frozenset[str]]]) -> dict[str, str]:
    named = ((node.get("$anchor"), pointer) for pointer, node, _ctx in nodes)
    return {f"#{name}": pointer for name, pointer in named if isinstance(name, str) and name}


def follow_root_ref(nodes: list[tuple[str, dict, frozenset[str]]]) -> dict | None:
    """The schema a root ``$ref`` ends at, or ``None`` if that cannot be told.

    Stops at the first schema that declares its own ``type``.
    """
    by_pointer = {ptr: node for ptr, node, _ctx in nodes}
    anchors = _anchors(nodes)
    node, seen = by_pointer.get("#"), set()
    while node is not None and "$ref" in node and "type" not in node:
        target = _local_target(node["$ref"], anchors)
        if target is None or target in seen:
            return None
        seen.add(target)
        node = by_pointer.get(target)
    return node


def recursive_refs(
    nodes: list[tuple[str, dict, frozenset[str]]],
) -> list[tuple[str, bool]]:
    """Return ``(node_pointer, through_defs)`` for each ``$ref`` that closes a loop.

    A reference that merely leads *to* a recursive schema is not reported.
    """
    anchors = _anchors(nodes)
    refs: list[tuple[str, str]] = []
    for pointer, node, _ctx in nodes:
        target = _local_target(node.get("$ref"), anchors)
        if target is not None:
            refs.append((pointer, target))

    targets = {target for _pointer, target in refs}
    leads_to = {t: {nxt for pointer, nxt in refs if _uses(t, pointer)} for t in targets}

    reachable: dict[str, set[str]] = {}
    for start in targets:
        seen, todo = {start}, [start]
        while todo:
            for nxt in leads_to[todo.pop()] - seen:
                seen.add(nxt)
                todo.append(nxt)
        reachable[start] = seen

    return [
        (pointer, _in_defs(pointer) or _in_defs(target))
        for pointer, target in refs
        if any(_uses(t, pointer) for t in reachable[target])
    ]


def reached_from(
    nodes: list[tuple[str, dict, frozenset[str]]], starts: list[str]
) -> set[str]:
    """Pointers of every subschema ``starts`` apply, inside them or through ``$ref``."""
    anchors = _anchors(nodes)
    reached: set[str] = set()
    todo = list(starts)
    for start in todo:  # grows while it runs
        if start in reached:
            continue
        for pointer, node, _ctx in nodes:
            if pointer not in reached and _uses(start, pointer):
                reached.add(pointer)
                target = _local_target(node.get("$ref"), anchors)
                if target is not None:
                    todo.append(target)
    return reached


def sharing_a_value(nodes: list[tuple[str, dict, frozenset[str]]]) -> set[str]:
    """Pointers of subschemas whose value another subschema may describe too.

    Closing one of them can contradict the other. Errs on the side of sharing.
    """
    beside: set[str] = set()
    starts: list[str] = []
    for pointer, node, _ctx in nodes:
        combining = [key for key in _COMBINING if key in node]
        if combining:
            beside.add(pointer)
            members = node.get("allOf")
            alone = combining in (["$ref"], ["anyOf"], ["oneOf"]) or (
                combining == ["allOf"] and isinstance(members, list) and len(members) == 1
            )
            if not alone or node.keys() - _NEUTRAL - {*combining}:
                starts.append(pointer)
    return beside | reached_from(nodes, starts)
