"""Best-effort, conservative auto-repair toward a provider-valid schema.

Repair makes a change only if :mod:`.safety` can show that a value the schema
accepts today still fits afterwards. Every change is reported as lossy, because it
changes what the schema accepts. Everything else is returned as ``manual_required``
with the reason, rather than guessed.
"""

from __future__ import annotations

from typing import Any

from .linter import lint
from .safety import Safety
from .walk import resolve_pointer


def _copy(value: object) -> Any:
    """A deep copy that shares nothing, not even an object used in two places.

    ``copy.deepcopy`` keeps such a link, and a fix in one place would edit the other.
    """
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    return [_copy(item) for item in value] if isinstance(value, list) else value


def repair(schema: object, provider: str) -> tuple[Any, dict]:
    """Return ``(fixed_schema, report)``.

    report = {auto_fixed: [...], lossy: [...], manual_required: [...], manual_reasons: {...}}
    Each entry is a short ``"<rule_id> @ <pointer>"`` string; ``manual_reasons`` maps
    each one left for a person to the reason.
    """
    fixed = _copy(schema)
    report: dict[str, Any] = {"auto_fixed": [], "lossy": []}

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
            node = resolve_pointer(fixed, finding.node_pointer)
            if not isinstance(node, dict):
                continue  # an earlier fix in this pass removed it
            tag = f"{finding.rule_id} @ {finding.json_pointer}"
            reason = safety.why_not(finding, node)
            if reason is not None:
                reasons[tag] = reason
                continue
            if finding.auto_repair == "strip":
                node.pop(finding.keyword, None)
                before_dropping = before_dropping or safety
            elif finding.auto_repair == "set_false":
                node[finding.keyword] = False
            else:  # fill_required
                # The names already listed keep their order; new ones follow property order.
                new = added.setdefault(finding.node_pointer, set())
                new.add(finding.json_pointer.removeprefix(f"{finding.node_pointer}/properties/"))
                listed = [name for name in node.get("required", []) if name not in new]
                filled = [name for name in node["properties"] if name in new]
                node["required"] = list(dict.fromkeys([*listed, *filled]))
            # Every fix changes what the schema accepts.
            report["auto_fixed"].append(tag)
            report["lossy"].append(tag)
            changed = True

    report["manual_required"] = list(reasons)
    report["manual_reasons"] = reasons
    return fixed, report
