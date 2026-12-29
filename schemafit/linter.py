"""The lint engine: apply a provider's declarative rule pack to a schema."""

from __future__ import annotations

import json
from importlib.resources import files

from .model import Finding
from .refs import follow_root_ref, is_external_ref, recursive_refs
from .regex_features import regex_features
from .walk import escape, walk

PROVIDERS: tuple[str, ...] = ("openai", "anthropic", "gemini", "mistral", "cohere")

_RULE_CACHE: dict[str, dict] = {}


def load_rule_pack(provider: str) -> dict:
    """Load a provider's JSON rule pack from packaged data (cached)."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider: {provider!r} (choose from {', '.join(PROVIDERS)})")
    if provider not in _RULE_CACHE:
        text = files("schemafit").joinpath("rules", f"{provider}.json").read_text(encoding="utf-8")
        _RULE_CACHE[provider] = json.loads(text)
    return _RULE_CACHE[provider]


def _is_object_schema(node: dict) -> bool:
    t = node.get("type")
    if t == "object":
        return True
    if isinstance(t, list | tuple) and "object" in t:
        return True
    # Untyped schema: a 'properties' key implies an object. But if an explicit
    # non-object type is declared, a stray 'properties' key does NOT make it one
    # (e.g. {"type": "array", "properties": {...}} is an array, not an object).
    if t is None:
        return "properties" in node
    return False


def _join(pointer: str, token: str) -> str:
    return f"{pointer}/{token}"


def _same_json_value(a: object, b: object) -> bool:
    """JSON equality. Python says ``True == 1``; JSON Schema does not."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def required_names(node: dict) -> list[str] | None:
    """The names in ``required``, or ``None`` if the keyword is malformed."""
    names = node.get("required", [])
    ok = isinstance(names, list | tuple) and all(isinstance(name, str) for name in names)
    return list(names) if ok else None


def _type_set(node: object) -> set[str]:
    """The declared types of a subschema, or an empty set if it declares none."""
    t = node.get("type") if isinstance(node, dict) else None
    if isinstance(t, str):
        return {t}
    return {x for x in t if isinstance(x, str)} if isinstance(t, list | tuple) else set()


def apply_rule(
    rule: dict, provider: str, nodes: list[tuple[str, dict, frozenset[str]]]
) -> list[Finding]:
    """Apply one rule across every walked node, returning findings."""
    kind = rule["kind"]
    out: list[Finding] = []

    def mk(node_ptr: str, json_ptr: str, keyword: str) -> Finding:
        return Finding(
            provider=provider,
            rule_id=rule["id"],
            kind=kind,
            node_pointer=node_ptr,
            json_pointer=json_ptr,
            keyword=keyword,
            reason=rule.get("reason", ""),
            severity=rule.get("severity", "error"),
            doc_url=rule.get("doc_url", ""),
            auto_repair=rule.get("auto_repair", "manual"),
        )

    if kind == "forbidden_keyword":
        kw = rule["keyword"]
        skip = rule.get("except_context")  # optional: another rule covers that context
        for ptr, node, ctx in nodes:
            if kw in node and skip not in ctx:
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "forbidden_keyword_in_context":
        kw = rule["keyword"]
        need = rule["context"]
        for ptr, node, ctx in nodes:
            if need in ctx and kw in node:
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "keyword_value_not_allowed":
        # The keyword is supported, but only with some values (``allowed``).
        kw = rule["keyword"]
        for ptr, node, _ctx in nodes:
            if kw in node and not any(_same_json_value(node[kw], ok) for ok in rule["allowed"]):
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "forbidden_regex_feature":
        # The keyword is supported, but not every regex feature inside it is.
        kw = rule["keyword"]
        banned = frozenset(rule["features"])
        for ptr, node, _ctx in nodes:
            pattern = node.get(kw)
            if isinstance(pattern, str) and regex_features(pattern) & banned:
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "scalar_values_only":
        # ``enum`` / ``const`` may hold strings, numbers, booleans and nulls only.
        kw = rule["keyword"]
        for ptr, node, _ctx in nodes:
            value = node.get(kw)
            values = value if kw == "enum" and isinstance(value, list | tuple) else [value]
            if any(isinstance(v, dict | list | tuple) for v in values):
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "forbidden_sibling":
        # The keyword is supported, but not beside any of ``siblings``.
        kw = rule["keyword"]
        for ptr, node, _ctx in nodes:
            if kw in node and any(sib in node for sib in rule["siblings"]):
                out.append(mk(ptr, _join(ptr, kw), kw))

    elif kind == "allof_nested_composition":
        # Two or more ``allOf`` members, one of which directly holds ``keywords``.
        for ptr, node, _ctx in nodes:
            members = node.get("allOf")
            if isinstance(members, list | tuple) and len(members) > 1:
                if any(isinstance(m, dict) and k in m for m in members for k in rule["keywords"]):
                    out.append(mk(ptr, _join(ptr, "allOf"), "allOf"))

    elif kind == "allof_type_conflict":
        # ``allOf`` members whose declared types share nothing.
        for ptr, node, _ctx in nodes:
            members = node.get("allOf")
            typed = [_type_set(m) for m in members] if isinstance(members, list | tuple) else []
            typed = [t for t in typed if t]
            if typed and not set.intersection(*typed):
                out.append(mk(ptr, _join(ptr, "allOf"), "allOf"))

    elif kind == "external_ref":
        for ptr, node, _ctx in nodes:
            if is_external_ref(node.get("$ref")):
                out.append(mk(ptr, _join(ptr, "$ref"), "$ref"))

    elif kind == "recursive_ref":
        # ``scope``: "defs" = loops through $defs/definitions, "root" = the others.
        scope = rule.get("scope")
        for ptr, through_defs in recursive_refs(nodes):
            if scope is None or through_defs == (scope == "defs"):
                out.append(mk(ptr, _join(ptr, "$ref"), "$ref"))

    elif kind == "object_requires":
        kw = rule["keyword"]
        val = rule["value"]
        for ptr, node, _ctx in nodes:
            if _is_object_schema(node) and node.get(kw) != val:
                # If the keyword is absent, point at the offending object node
                # (a "<ptr>/<kw>" pointer would not resolve in the source).
                json_ptr = _join(ptr, kw) if kw in node else ptr
                out.append(mk(ptr, json_ptr, kw))

    elif kind == "required_must_be_names":
        for ptr, node, _ctx in nodes:
            if required_names(node) is None:
                out.append(mk(ptr, _join(ptr, "required"), "required"))

    elif kind == "object_all_properties_required":
        for ptr, node, _ctx in nodes:
            props = node.get("properties")
            required = required_names(node)
            if _is_object_schema(node) and isinstance(props, dict) and required is not None:
                for name in props:
                    if name not in required:
                        # Point at the property that should be required (resolves).
                        out.append(mk(ptr, _join(_join(ptr, "properties"), escape(name)), name))

    elif kind == "forbidden_additional_properties_schema":
        for ptr, node, _ctx in nodes:
            if isinstance(node.get("additionalProperties"), dict):
                out.append(mk(ptr, _join(ptr, "additionalProperties"), "additionalProperties"))

    elif kind == "root_must_be_object":
        if not nodes:  # ``true`` / ``false`` as the whole schema
            out.append(mk("#", "#", "type"))
        for ptr, node, _ctx in nodes:
            # Cohere requires the top-level schema to declare a literal
            # ``"type": "object"``. An implicit object (only ``properties``,
            # no ``type``) or a union type (``["object", "null"]``) is rejected
            # by Cohere at runtime, so it must fail the lint too. Check the raw
            # ``type`` keyword directly rather than via ``_is_object_schema()``,
            # which intentionally accepts those broader shapes elsewhere.
            by_ref = rule.get("allow_root_ref") and "$ref" in node and "type" not in node
            if ptr == "#" and by_ref:
                target = follow_root_ref(nodes)
                if target is not None and target.get("type") != "object":
                    out.append(mk(ptr, _join(ptr, "$ref"), "$ref"))
                continue
            if ptr == "#" and node.get("type") != "object":
                json_ptr = _join(ptr, "type") if "type" in node else ptr
                out.append(mk(ptr, json_ptr, "type"))

    elif kind == "object_min_one_required":
        for ptr, node, _ctx in nodes:
            if _is_object_schema(node) and required_names(node) == []:
                json_ptr = _join(ptr, "required") if "required" in node else ptr
                out.append(mk(ptr, json_ptr, "required"))

    else:  # defensive: unknown rule kind in a pack
        raise ValueError(f"unknown rule kind: {kind!r} (rule {rule.get('id')!r})")

    return out


def lint(schema: object, provider: str) -> list[Finding]:
    """Lint ``schema`` against one provider; return sorted findings."""
    pack = load_rule_pack(provider)
    nodes = list(walk(schema, context=frozenset({"root"})))
    findings: list[Finding] = []
    for rule in pack.get("rules", []):
        findings.extend(apply_rule(rule, provider, nodes))
    findings.sort(key=lambda f: (f.json_pointer, f.rule_id, f.keyword))
    return findings


def lint_multi(schema: object, providers: list[str]) -> dict[str, list[Finding]]:
    return {p: lint(schema, p) for p in providers}


def has_errors(findings: list[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)
