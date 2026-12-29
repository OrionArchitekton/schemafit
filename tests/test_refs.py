"""Finding reference loops: the right ones, and in schemas with many definitions."""

from __future__ import annotations

import random
import tracemalloc

import pytest

from schemafit import lint, repair
from schemafit.refs import in_place, parts_of, recursive_refs, uses
from schemafit.walk import walk

_MANY = 4000


def _chain(closed: bool) -> dict:
    """Definitions that each lead to the next one, and the last to the first if ``closed``."""
    defs = {f"D{i}": {"$ref": f"#/$defs/D{i + 1}"} for i in range(_MANY)}
    defs[f"D{_MANY}"] = {"$ref": "#/$defs/D0"} if closed else {"type": "string"}
    return {"type": "object", "properties": {"d": {"$ref": "#/$defs/D0"}}, "$defs": defs}


@pytest.mark.parametrize("closed", [False, True])
def test_many_definitions_need_little_memory_and_few_steps(closed):
    """Limits that do not depend on the speed of the machine. Keeping every definition that
    each one leads to took 400 MB and more, and 16 million steps."""
    nodes = list(walk(_chain(closed)))
    steps = 0

    def counted(outer: str, inner: str) -> bool:
        nonlocal steps
        steps += 1
        return uses(outer, inner)

    tracemalloc.start()
    try:
        found = recursive_refs(nodes, counted)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(found) == (_MANY + 1 if closed else 0)
    assert peak < 30_000_000
    assert steps < 10 * len(nodes)


def test_lint_reports_nothing_recursive_in_a_long_chain():
    assert [f for f in lint(_chain(closed=False), "gemini") if f.kind == "recursive_ref"] == []


def _slowly(nodes: list, applies) -> list[str]:
    """The same answer straight from the definition: follow every reference on its own."""
    refs = [(pointer, node["$ref"]) for pointer, node, _ctx in nodes if "$ref" in node]
    found = []
    for pointer, target in refs:
        seen, todo = {target}, [target]
        while todo:
            at = todo.pop()
            new = {leads_to for source, leads_to in refs if applies(at, source)} - seen
            seen |= new
            todo += new
        if any(applies(at, pointer) for at in seen):
            found.append(pointer)
    return found


def _random_part(rng: random.Random, places: list[str], depth: int) -> dict:
    if depth == 0 or rng.random() < 0.4:
        return {"$ref": rng.choice(places)} if rng.random() < 0.8 else {}
    inner = [_random_part(rng, places, depth - 1) for _ in range(3)]
    return rng.choice([
        {"anyOf": inner[:2]},
        {"allOf": inner[:1], "items": inner[1]},
        {"properties": {"a": inner[0], "$defs": inner[1]}},
        {"$defs": {"N": inner[0]}, "not": inner[1]},
        {"$ref": rng.choice(places), "properties": {"a": inner[0]}},
    ])  # fmt: skip


def _random_places(rng: random.Random) -> list:
    """What ``walk`` finds in a random schema."""
    names = [f"D{i}" for i in range(rng.choice([2, 4, 8]))]
    places = ["#", "#/properties/a", *(f"#/$defs/{name}" for name in names)]
    places += [f"#/$defs/D0/{end}" for end in ("properties/a", "anyOf/0", "$defs/N", "items")]
    schema = {
        "properties": {"a": _random_part(rng, places, 2)},
        "$defs": {name: _random_part(rng, places[2:], 2) for name in names},
    }
    return list(walk(schema))


@pytest.mark.parametrize("applies", [uses, in_place])
def test_loops_are_the_same_as_by_following_every_reference(applies):
    rng = random.Random(5)
    with_loops = without = 0
    for _ in range(400):
        nodes = _random_places(rng)
        found = [pointer for pointer, _through_defs in recursive_refs(nodes, applies)]
        assert found == _slowly(nodes, applies), nodes[0]
        with_loops += bool(found)
        without += not found
    assert with_loops > 50 and without > 50  # else this compares nothing


def test_the_parts_of_a_place_lead_to_all_that_it_uses_in_order():
    rng = random.Random(6)
    for _ in range(200):
        places = [pointer for pointer, _node, _ctx in _random_places(rng)]
        parts = parts_of(places)
        for outer in {*places, *(f"{place}/anyOf" for place in places)}:
            found, todo = [], [outer]
            while todo:
                place = todo.pop()
                found += [place] if place in places else []
                todo += reversed(parts.get(place, ()))
            assert found == [place for place in places if uses(outer, place)], (outer, places)


def test_repair_reads_a_chain_of_definitions():
    schema = {**_chain(closed=False), "additionalProperties": False}
    schema["$defs"] = {f"D{i}": {"$ref": f"#/$defs/D{i + 1}"} for i in range(50)}
    schema["$defs"]["D50"] = {"type": "string"}
    assert repair(schema, "openai")[0]["required"] == ["d"]
