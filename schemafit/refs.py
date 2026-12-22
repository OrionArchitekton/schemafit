"""Reason about ``$ref`` targets: external references and reference loops.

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
    return {f"#{node['$anchor']}": ptr for ptr, node, _ctx in nodes if "$anchor" in node}


def follow_root_ref(nodes: list[tuple[str, dict, frozenset[str]]]) -> dict | None:
    """The schema a root ``$ref`` ends at, or ``None`` if that cannot be told."""
    by_pointer = {ptr: node for ptr, node, _ctx in nodes}
    anchors = _anchors(nodes)
    node, seen = by_pointer.get("#"), set()
    while node is not None and "$ref" in node:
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
