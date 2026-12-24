"""Reason about ``$ref`` targets: external references and reference loops.

Works on the pointers ``walk`` yields and never fetches anything. References to
``#``, ``#/...`` and a named ``$anchor`` are followed; one that points nowhere is
ignored rather than guessed at.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from urllib.parse import unquote

DEFS_KEYS = ("$defs", "definitions")
# Keywords whose children are keyed by a user-chosen name, not by a keyword.
_NAMED_CHILD_KEYS = (
    *DEFS_KEYS, "properties", "patternProperties", "dependentSchemas", "dependencies",
)
_SAME_VALUE = re.compile(
    r"(/(allOf|anyOf|oneOf)/\d+|/(not|if|then|else)|/(dependentSchemas|dependencies)/[^/]+)*"
)


def is_external_ref(ref: object) -> bool:
    """True if ``ref`` points outside this schema document."""
    return isinstance(ref, str) and not ref.startswith("#")


def _in_defs(pointer: str) -> bool:
    """True if ``pointer`` passes through a definitions block.

    A property that is merely *named* ``definitions`` does not count.
    """
    tokens = iter(pointer.split("/")[1:])
    for token in tokens:
        if token in DEFS_KEYS:
            return True
        if token in _NAMED_CHILD_KEYS:
            next(tokens, None)  # skip the user-chosen name
    return False


def uses(outer: str, inner: str) -> bool:
    """True if validating ``outer`` directly applies the subschema at ``inner``.

    Definitions nested under ``outer`` only apply once something refers to them.
    """
    if inner == outer:
        return True
    return inner.startswith(outer + "/") and not _in_defs(inner[len(outer) :])


def inside(outer: str, inner: str) -> bool:
    """True if ``inner`` is ``outer`` or anywhere below it, definitions included."""
    return inner == outer or inner.startswith(outer + "/")


def in_place(outer: str, inner: str) -> bool:
    """True if ``inner`` applies to the very value ``outer`` does, not to a part of it."""
    return inner.startswith(outer) and bool(_SAME_VALUE.fullmatch(inner[len(outer) :]))


def local_target(ref: object, anchors: dict[str, str]) -> str | None:
    """The JSON Pointer a local ``$ref`` leads to, or ``None`` if it is not one."""
    if not isinstance(ref, str):
        return None
    if ref in anchors:
        return anchors[ref]
    return unquote(ref) if ref == "#" or ref.startswith("#/") else None


def anchors_of(nodes: list[tuple[str, dict, frozenset[str]]]) -> dict[str, str]:
    """Where each ``$anchor`` is. A name used twice, or one that reads as a path, is out."""
    named = [
        (name, pointer)
        for pointer, node, _ctx in nodes
        if isinstance(name := node.get("$anchor"), str) and name and name[0] != "/"
    ]
    times = Counter(name for name, _pointer in named)
    return {f"#{name}": pointer for name, pointer in named if times[name] == 1}


def follow_root_ref(nodes: list[tuple[str, dict, frozenset[str]]]) -> dict | None:
    """The schema a root ``$ref`` ends at, or ``None`` if that cannot be told.

    Stops at the first schema that declares its own ``type``.
    """
    by_pointer = {ptr: node for ptr, node, _ctx in nodes}
    anchors = anchors_of(nodes)
    node, seen = by_pointer.get("#"), set()
    while node is not None and "$ref" in node and "type" not in node:
        target = local_target(node["$ref"], anchors)
        if target is None or target in seen:
            return None
        seen.add(target)
        node = by_pointer.get(target)
    return node


def _around(pointer: str) -> Iterator[str]:
    """``pointer`` and every place it is in, up to the root."""
    while pointer:
        yield pointer
        pointer = pointer.rpartition("/")[0]


def parts_of(places: Collection[str]) -> dict[str, list[str]]:
    """The next of ``places`` below each one that it ``uses``, in the order of ``places``.

    A keyword between two places, such as an ``anyOf``, has an entry as well.
    """
    parts: dict[str, list[str]] = {}
    for place in places:
        for outer in _around(place.rpartition("/")[0]):
            if uses(outer, place):
                parts.setdefault(outer, []).append(place)
            if outer in places:
                break
    return parts


def targets_first(leads_to: dict[str, list[str]]) -> list[str]:
    """Each place after all that it leads to, loops aside. Does not recurse."""
    order: list[str] = []
    seen: set[str] = set()
    for start in leads_to:
        todo = [(start, False)]
        while todo:
            place, finished = todo.pop()
            if finished:
                order.append(place)
            elif place not in seen:
                seen.add(place)
                todo.append((place, True))
                todo += [(target, False) for target in leads_to[place]]
    return order


def _groups(leads_to: dict[str, list[str]]) -> dict[str, str]:
    """A name for the group of each place: places that lead to each other share one.

    These are the strongly connected components, by Kosaraju's algorithm. Time and memory
    grow with the number of places and references, and it does not recurse.
    """
    led_from: dict[str, list[str]] = {place: [] for place in leads_to}
    for place, targets in leads_to.items():
        for target in targets:
            led_from[target].append(place)
    group: dict[str, str] = {}
    for start in reversed(targets_first(leads_to)):
        waiting = [start]
        while waiting:
            place = waiting.pop()
            if place not in group:
                group[place] = start
                waiting += led_from[place]
    return group


def recursive_refs(
    nodes: list[tuple[str, dict, frozenset[str]]],
    applies: Callable[[str, str], bool] = uses,
) -> list[tuple[str, bool]]:
    """Return ``(node_pointer, through_defs)`` for each ``$ref`` that closes a loop.

    A reference that merely leads *to* a recursive schema is not reported. With
    ``applies=in_place`` only loops that never reach a smaller value count. ``applies``
    is asked only about a place and the places it is in.
    """
    anchors = anchors_of(nodes)
    refs: list[tuple[str, str]] = []
    for pointer, node, _ctx in nodes:
        target = local_target(node.get("$ref"), anchors)
        if target is not None:
            refs.append((pointer, target))

    leads_to: dict[str, list[str]] = {target: [] for _pointer, target in refs}
    # Per reference, the targets that apply it when they are applied themselves.
    applied_by = [
        [place for place in _around(pointer) if place in leads_to and applies(place, pointer)]
        for pointer, _target in refs
    ]
    for places, (_pointer, target) in zip(applied_by, refs, strict=True):
        for place in places:
            leads_to[place].append(target)

    # Such a target leads to where the reference leads. If that leads back, it is a loop.
    group = _groups(leads_to)
    return [
        (pointer, _in_defs(pointer) or _in_defs(target))
        for places, (pointer, target) in zip(applied_by, refs, strict=True)
        if any(group[place] == group[target] for place in places)
    ]
