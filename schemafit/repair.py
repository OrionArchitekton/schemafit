"""Best-effort, conservative auto-repair toward a provider-valid schema.

Repair is deliberately limited to transforms that are *safe* or whose lossiness
is reported. It never silently changes meaning without flagging it. Transforms
it cannot perform safely are returned as ``manual_required`` rather than guessed.
"""

from __future__ import annotations

import copy
from typing import Any

from .linter import lint
from .refs import reached_from, sharing_a_value
from .walk import resolve_pointer, walk


def repair(schema: object, provider: str) -> tuple[Any, dict]:
    """Return ``(fixed_schema, report)``.

    report = {auto_fixed: [...], lossy: [...], manual_required: [...]}
    Each entry is a short ``"<rule_id> @ <pointer>"`` string.
    """
    fixed = copy.deepcopy(schema)
    report: dict[str, list[str]] = {"auto_fixed": [], "lossy": [], "manual_required": []}

    nodes = list(walk(fixed))
    shared = sharing_a_value(nodes)
    # Loosening a schema under ``not`` or ``if`` tightens the whole, and vice versa.
    inverted = reached_from(
        nodes, [f"{ptr}/{key}" for ptr, node, _ctx in nodes for key in ("not", "if") if key in node]
    )

    # Re-lint the working copy; apply fixes by each rule's declared strategy.
    for finding in lint(fixed, provider):
        if finding.severity != "error":
            continue  # warnings don't fail CI; leave them for the author
        node = resolve_pointer(fixed, finding.node_pointer)
        if not isinstance(node, dict):
            # The node was removed/overwritten by an earlier fix in this pass —
            # already handled; do not emit a dangling tag.
            continue
        tag = f"{finding.rule_id} @ {finding.json_pointer}"

        strategy = finding.auto_repair
        if finding.node_pointer in inverted:
            strategy = "manual"
        elif strategy == "set_false" and finding.node_pointer in shared:
            strategy = "manual"  # closing it could contradict the schema beside it
        if strategy == "strip":
            # Dropping a validation constraint is provider-valid but lossy.
            if finding.keyword in node:
                del node[finding.keyword]
                report["auto_fixed"].append(tag)
                report["lossy"].append(tag)
        elif strategy == "set_false":
            # Closing an object always changes what it accepts.
            node[finding.keyword] = False
            report["auto_fixed"].append(tag)
            report["lossy"].append(tag)
        elif strategy == "fill_required":
            props = node.get("properties")
            if isinstance(props, dict):
                required = node.get("required", [])
                node["required"] = required + [name for name in props if name not in required]
                report["auto_fixed"].append(tag)
                report["lossy"].append(tag)  # optional fields made required
            else:
                report["manual_required"].append(tag)
        else:
            # "manual": structural rewrites (anyOf/oneOf removal, dict->object)
            # are unsafe to guess — surface for a human.
            report["manual_required"].append(tag)

    return fixed, report
