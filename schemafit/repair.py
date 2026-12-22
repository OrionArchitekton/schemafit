"""Best-effort, conservative auto-repair toward a provider-valid schema.

Repair makes a change only if :mod:`.safety` can show that a value the schema
accepts today still fits afterwards. That is one value, not every value, so a change
that alters what fits is reported as lossy, and ``lossy_reasons`` says in words how.
Everything else is returned as ``manual_required`` with the reason and the next step,
rather than guessed.
"""

from __future__ import annotations

from typing import Any

from .linter import lint
from .safety import Safety
from .walk import resolve_pointer, unescape

# Constraints that every value passes, so nothing is lost without them.
_CHECKS_NOTHING = (("minLength", 0), ("minItems", 0))


def _copy(value: object) -> Any:
    """A deep copy that shares nothing, not even an object used in two places.

    ``copy.deepcopy`` keeps such a link, and a fix in one place would edit the other. A
    tuple becomes a list, because ``json`` writes both as an array.
    """
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    return [_copy(item) for item in value] if isinstance(value, list | tuple) else value


def repair(schema: object, provider: str) -> tuple[Any, dict]:
    """Return ``(fixed_schema, report)``.

    report = {auto_fixed: [...], lossy: [...], lossy_reasons: {...},
              manual_required: [...], manual_reasons: {...}}
    Each entry is a short ``"<rule_id> @ <pointer>"`` string. ``lossy_reasons`` maps each
    change to what it does to the values that fit, and ``manual_reasons`` maps each place
    left for a person to the reason and the next step.
    """
    fixed = _copy(schema)
    report: dict[str, Any] = {"auto_fixed": [], "lossy": [], "lossy_reasons": {}}

    # One fix can make another one safe, so go on until nothing changes.
    before_dropping: Safety | None = None
    added: dict[str, set[str]] = {}
    changed = True
    while changed:
        changed = False
        reasons: dict[str, str] = {}
        safety = Safety(fixed, before_dropping)
        for finding in lint(fixed, provider):
            if finding.severity != "error":
                continue  # warnings don't fail CI; leave them for the author
            strategy = finding.auto_repair
            node = resolve_pointer(fixed, finding.node_pointer)
            if not isinstance(node, dict):
                if strategy != "manual":
                    continue  # an earlier fix in this pass removed it
                node = {}  # or the whole schema is ``true`` or ``false``
            # Closing is about the object. Its ``additionalProperties`` can be one as well.
            place = finding.node_pointer if strategy == "set_false" else finding.json_pointer
            tag = f"{finding.rule_id} @ {place}"
            reason = safety.why_not(finding, node)
            if reason is not None:
                reasons[tag] = reason
                continue
            loss = None
            if strategy == "strip":
                dropped = node.pop(finding.keyword, None)
                if dropped is not False and (finding.keyword, dropped) not in _CHECKS_NOTHING:
                    loss = f"a value that only {finding.keyword!r} ruled out now fits"
                before_dropping = before_dropping or safety
            elif strategy == "set_false":
                node[finding.keyword] = False
                loss = "a value with a key that is not in properties no longer fits"
            else:  # fill_required
                # The names already listed keep their order; new ones follow property order.
                new = added.setdefault(finding.node_pointer, set())
                missing = unescape(finding.json_pointer.rpartition("/")[2])
                new.add(missing)
                loss = f"a value that leaves out {missing!r} no longer fits"
                listed = [name for name in node.get("required", []) if name not in new]
                filled = [name for name in node["properties"] if name in new]
                node["required"] = list(dict.fromkeys([*listed, *filled]))
            report["auto_fixed"].append(tag)
            if loss is not None:
                report["lossy"].append(tag)
                report["lossy_reasons"][tag] = loss
            changed = True

    report["manual_required"] = list(reasons)
    report["manual_reasons"] = reasons
    return fixed, report
