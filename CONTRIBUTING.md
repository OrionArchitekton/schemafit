# Contributing to schemafit

Thanks for your interest! schemafit aims to be a small, dependency-free, and
well-grounded tool.

## Ground rules

- **Every rule must cite a real source, and the source sets the severity.**
  - The provider's docs or code say it is rejected: `error`.
  - The docs name it as unsupported, or state a requirement, but not what happens
    if you break it: `error`, and the `reason` or the pack's `doc` says so.
  - The provider accepts the keyword but ignores it: `warning`.
  - The rule extends a documented one to something the docs do not name:
    `warning`, unless the docs name the whole class.
  - The source is weaker, such as a bug report, an example or an SDK's behavior:
    `warning`, and the `reason` says so. No speculative rules.
  - One exception: a malformed `required` is not valid JSON Schema anywhere, so
    that `error` cites the JSON Schema reference.
- **Never auto-repair a keyword the provider accepts.** A `warning` must use
  `"auto_repair": "manual"`. If only some values are rejected, use a kind that
  looks at the value.
- **Keep the core dependency-free.** The lint path is stdlib-only by design.
- **Rule packs are data.** Add or change constraints in
  `schemafit/rules/<provider>.json`, not in code, wherever possible.

## Dev setup

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check .
pytest -q
schemafit demo
```

## Adding a provider rule

1. Add a rule object to `schemafit/rules/<provider>.json` with a stable `id`,
   a `kind` the engine supports, a `reason`, a `severity`, and a `doc_url`.
2. Add a test in `tests/test_provider_docs_rules.py` that pins the documented
   behavior (assert it fires on a bad schema and not on a good one).
3. Run `ruff check . && pytest -q`.

### Rule kinds

| kind | extra fields | fires when |
|---|---|---|
| `forbidden_keyword` | `keyword`, optional `except_context` | the keyword is present |
| `forbidden_keyword_in_context` | `keyword`, `context` | the keyword is present in that position (`root`, `property`, `array_items`, `anyOf_member`, ...) |
| `keyword_value_not_allowed` | `keyword`, `allowed` | the keyword has a value outside `allowed` |
| `forbidden_regex_feature` | `keyword`, `features` | the regex uses a listed feature: `anchor`, `lookaround`, `backreference`, `word_boundary` |
| `forbidden_sibling` | `keyword`, `siblings` | the keyword sits beside any of `siblings` |
| `scalar_values_only` | `keyword` (`enum` or `const`) | a value is an object or an array |
| `external_ref` | none | `$ref` points outside the schema |
| `recursive_ref` | optional `scope`: `defs` or `root` | a `$ref` closes a loop, through `$defs` or not |
| `allof_nested_composition` | `keywords` | `allOf` has two or more members and one directly holds a listed keyword |
| `allof_type_conflict` | none | `allOf` members declare types with nothing in common |
| `object_requires` | `keyword`, `value` | an object does not set the keyword to that value |
| `required_must_be_names` | none | `required` is not a list of strings |
| `object_all_properties_required` | none | a property is missing from `required` |
| `object_min_one_required` | none | an object has no `required` field |
| `root_must_be_object` | optional `allow_root_ref` | the root is not `type: object`; with `allow_root_ref`, a root `$ref` is judged by the schema it leads to |
| `forbidden_additional_properties_schema` | none | `additionalProperties` is a schema |

## Adding a new rule *kind*

Implement it in `schemafit/linter.py::apply_rule` and, if auto-fixable, in
`schemafit/repair.py`. A repair may only make a change that `schemafit/safety.py`
can show is safe. Anything else must be reported as `manual_required` with the
reason, never guessed.

## Pull requests

Keep PRs focused. Include tests. CI (ruff + pytest + `schemafit demo`) must be
green.
