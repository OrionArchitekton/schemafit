# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.6.1] - unreleased

### Fixed
- **`repair` no longer slows down on many definitions that point at each other.** This was
  new in 0.6.0. A chain of 800 definitions took about 5 seconds if it was not listed in
  order, and about a minute if it ended in something left for you, such as an optional
  string with a `pattern`. Both now take 0.04 seconds. The results are the same as in 0.6.0.
- **A provider or file named twice is checked once.** With `--live-verify` each was asked
  twice and the second answer replaced the first. A refusal could then be missing from the
  report, and if it was the provider that was named twice, the exit code was 0.
- **SARIF calls standard input `<stdin>`**, in the `uri` as `%3Cstdin%3E`. It was `stdin`,
  which leads to a file with that name, so their findings could not be told apart. If you
  look for `stdin` in a report, look for the new name.
- **Input that is not UTF-8 gives a clear message and exit code 2**, for `lint` and `repair`,
  from a file or from standard input. It ended in a traceback and exit code 1, which means
  that the schema has an error. In a C locale, as in many containers, broken text from
  standard input even went through. Standard input is now read as UTF-8 in every locale.
- **`lint` no longer fails on a character that your terminal cannot show.** It writes it as
  an escape, such as `\xe9`. It ended in a traceback and exit code 1.
- **`lint` looks inside tuples**, as `repair` does since 0.6.0. A schema built in Python can
  hold a tuple where JSON has an array. `lint` skipped what was in it, called a `required`
  that is a tuple malformed, and so could miss errors or report one that is none.
- **The benchmark script takes `true` and `false` as schemas**, and stops if a report is
  about another file than asked for or does not fit the exit code.

## [0.6.0] - 2026-12-23

Every rule was checked against the provider's own documentation. Several were
wrong. **Expect different results:** Anthropic now fails any schema with an
object that does not set `additionalProperties: false`. Without `--strict`, Mistral
now fails only a malformed `required`.

**`--live-verify` behaves differently.** Without a key it no longer confirms or refuses
anything, and a `400` that does not name the schema is no longer called a refusal of the
schema.

### Changed
- **`--live-verify` without a key confirms nothing.** The mock used to repeat the static
  check as `confirmed_by_provider: true` or `false`, and could report `*-live-rejection`
  or `*-drift`, although no provider had been asked. Now the value is `null` in the entry
  and in every finding, and the exit code is that of the static check. A Cohere schema with
  a regex anchor used to exit 1 with `cohere-drift`; it now exits 0 with the static warning.
- **JSON and SARIF say who was asked.** With `--live-verify`, each provider's entry in the
  JSON output has a `live_verify` block with `client`, `verdict` and `detail`. SARIF has the
  same per file and provider in the run's `properties.live_verify`. Without a key the client
  is `mock` and the verdict `not_sent`.
- **An HTTP 400 counts as a refusal of the schema only if the answer names the schema** in
  a way the provider documents. Any other 400, such as `Invalid max_tokens`, is a new
  finding, `<provider>-request-error`, with the provider's message, exit code 1 and
  `confirmed_by_provider: null`. It used to be reported as `*-drift` or `*-live-rejection`.
  That includes a 400 whose text gets lost on the way, which used to exit 0.
  Anthropic documents no such way, so there every 400 is a request error. The README has the
  rule for each provider.
- **`benchmarks/run.py` stops on an incomplete run.** It used to skip a file it could not
  read, count it anyway and exit 0. Now it names every unreadable, repeated or incompletely
  checked file, prints no totals and exits 1. A complete run prints the version it measured
  and the number of distinct schemas and of completed provider results.
- `schemafit demo` says "breaks a published anthropic rule" where it said "rejected by
  anthropic". The demo asks no provider.
- In Python, `schemafit.live.interpret_response` takes the provider and returns a
  `LiveResult`, and `live_modeled_rejects` is gone.

### Fixed
- **Anthropic: supported keywords are no longer errors, and `repair` no longer
  deletes them.** `pattern` is an error only for backreferences, lookarounds and
  word boundaries. `format` is an error only outside the ten documented values.
  `minItems` is an error only for values other than 0 and 1.
- **Anthropic: `minLength` and `maxLength` are warnings.** The API accepts them
  and does not enforce them.
- **Anthropic: `minProperties` and `maxProperties` are warnings.** The docs do
  not mention them.
- **OpenAI: `default` is a warning, and `repair` no longer deletes it.** The
  guide does not say it is rejected.
- **Mistral: both rules are warnings.** They come from an example in the docs,
  not from a stated requirement.
- **Gemini: `$ref` warns only when it is recursive**, and the `oneOf` text now
  says what the API does with it.
- **Gemini: the opt-in live probe sends `responseJsonSchema`**, the field these
  rules describe, instead of the older `responseSchema`.
- **Anthropic: the opt-in live probe sends the tool with `strict: true`.** Without it,
  the limits these rules describe do not apply, and an accepted request proved
  little. The default model is now `claude-haiku-5-5`, because the earlier one is
  retired, and the request asks for API version `2026-10-21`, as in the docs for strict
  tools.
- **`repair` keeps your key order.** It used to sort every key, and models write
  properties in schema order. Names added to `required` follow property order.
- **`repair` makes a change only if it can show that something the schema accepts
  today still fits afterwards.** It could turn a usable schema into one that nothing
  satisfies: by requiring a property that is recursive, `false` or otherwise
  impossible, or by closing an object that needs a name it does not list
  (`required`, `minProperties`, an object `const` or `enum`, a second schema for the
  same value, a `$ref` into the part that is replaced, and similar). Those places are
  now left for you, so expect more `MANUAL` lines. If any `$ref` leads to a place
  `repair` does not read, such as `components`, it changes nothing. `repair` keeps at
  least one value that fits today; it does not promise that every value that fits today
  still fits.
- **`repair` changes nothing in a schema that is not all in one draft it knows.** It knows
  draft-04, draft-06, draft-07, 2019-09 and 2020-12, by their exact addresses. If a part
  has a `$schema` that names another draft than the root, or if any `$schema` is something
  else, such as a dialect of your own, draft-03 or `http://json-schema.org/schema#`, all
  of it is left for you, and the `MANUAL` line says what to do. `repair` used to read such
  schemas as draft 2020-12 and could require a property that cannot have a value.
  GenSON writes `http://json-schema.org/schema#` by default: put the address of your draft
  there first, because validators do not agree on which draft that one is.
- **`repair` looks inside tuples.** A schema built in Python can hold a tuple where JSON has
  an array. `repair` skipped what was in it, and now returns a list there.
- **`repair` reports `true` or `false` as the whole schema** as a place left for you, for
  OpenAI and Cohere. `lint` had an error there, and `repair` said `manual_required=0`.
- **Schemas with thousands of definitions no longer run out of memory.** The search for
  reference loops needed 400 MB for a chain of 4,000 definitions, and now needs 2 MB.
- **`repair` goes on until it finds nothing more to fix**, so a second run changes
  nothing, unless the first one dropped a constraint: then a property it left as
  impossible can have become possible.
- **`repair` no longer edits two places when one Python object is used in both.**
- **Every place has an entry of its own in the output.** `/` and `~` in a property name
  are escaped in pointers, as JSON Pointer asks: a property `a/b` is now reported as
  `#/properties/a~1b`. In the report of `repair`, an entry about closing an object names
  the object, not its `additionalProperties`.
- **`repair` no longer lists a change as lossy when nothing is lost**, for example when it
  drops `uniqueItems: false`.
- **A `required` that is not a list of strings is an error for every provider.**
  It used to crash the OpenAI and Mistral checks or pass unnoticed, for example
  `"required": true` on a property.
- `doc_url` on every provider error points at the provider's own docs or code, not
  at a third-party issue. The `required` check above cites the JSON Schema
  reference.

### Added
- **Anthropic errors:** `additionalProperties: false` missing on an object;
  `oneOf`; `not`; `multipleOf`; `anyOf` beside `type` or `properties`; nested or
  conflicting `allOf`; objects or arrays in `enum` and `const`; external `$ref`;
  recursion through `$defs`. Warnings: loops outside `$defs`, `anyOf` beside
  other structural keywords, `nullable`.
- **OpenAI errors:** root that is not an object, also when a root `$ref` leads to
  something else; `anyOf` at the root; `oneOf`
  outside array items; `allOf`, `not`, `if`, `then`, `else`, `dependentRequired`,
  `dependentSchemas`; undocumented `format` values such as `uri`;
  `uniqueItems: true`.
- **Gemini warnings:** keywords the API ignores (lengths, property counts,
  `uniqueItems`, `contains`, `allOf`), and `anyOf` or `oneOf` beside `type`.
- **Cohere warnings:** regex anchors and lookarounds in `pattern`, and `format`
  values outside the documented four.
- `repair` says what each change costs, and for each place it left why and what to do
  next: in `LOSSY` and `MANUAL` lines in the CLI, and as `lossy_reasons` and
  `manual_reasons` in the report of the Python function. For example: "a value that
  leaves out 'x' no longer fits".
- New rule kinds for value-aware and structural checks, listed in
  `CONTRIBUTING.md`. Existing kinds and rule files work as before.
- `benchmarks/RESULTS-2026-12-21.md`: the same 50 schemas under the old and the
  corrected rules. It is a static check against the providers' published rules. No
  schema was sent to a provider.
- `jsonschema` as a development dependency, used only by the tests of `repair`. The
  package itself still has no dependencies.

### Removed
- `gemini-anyof-version-sensitive` and `gemini-open-dict-version-sensitive`.
  Gemini's docs list both `anyOf` and schema-valued `additionalProperties` as
  supported.

### Known
- **Name each provider and each file only once with `--live-verify`.** If you name one twice
  and the two answers differ, the first answer can be missing from the report.
- **We have never made a real provider call.** `--live-verify` was tested with simulated
  answers only.

## [0.5.1] - 2026-10-24

### Changed
- Human-readable `lint` output now puts a colon after the PASS/FAIL status
  (`[anthropic] FAIL: 2 error(s), 0 warning(s)`) instead of a long dash, so the
  output pastes cleanly into docs, issues, and plain-ASCII terminals. The
  `--live-verify` help text gets the same fix. JSON and SARIF output are
  unchanged, and exit codes are unchanged.

### Docs
- README install section reflects that schemafit is published on PyPI
  (`pip install schemafit`) and GHCR; the old "once the first release is
  tagged" text is gone.
- README gains a no-setup demo: one `uvx` command that lints an inline schema
  against all five providers, with its real output.
- GitHub Action and pre-commit examples pinned to `v0.5.0` (was `v0.1.0`).
- README links to `benchmarks/` and `schemafit/rules/` are absolute, so they
  resolve on the PyPI project page.
- README notes that the 88% headline, a static check against published rules, is
  the OpenAI strict-mode number, and gives the numbers of the same check for
  Anthropic and Cohere for teams not using strict mode.
- New `docs/launch/`: Show HN draft and draft tag notes for this release.

## [0.5.0] - 2026-06-28

### Added
- **Automatic rule-pack drift detection** (AMBITIOUS v0.5 cut per MAP) — when
  `--live-verify` (mock-default, hermetic) is used and a provider's live verdict
  rejects while the static pack had no errors, a `*-drift` finding (kind "drift",
  rule_id e.g. `cohere-drift`) is emitted. Reuses `Finding`, `report.*`, SARIF
  paths exactly. MockProviderClient extended for hermetic sentinel-driven
  simulation on dedicated `fixtures/drift-mock-bad.json` (static-clean for
  cohere + sentinel forces mock reject to model "pack lagged provider docs").
  Abstain never fails; real calls opt-in via key; doc_url foundation from packs
  preserved. CLI/docker proofs exercise `cohere-drift` + FAIL exit=1.
- Version bump 0.4.0 → 0.5.0; tests, ruff, CI sequence, docker all green.
- No core deps added; no LOCKED-OUT or DEFER items touched.

### Notes
- Drift completes the live foundation shipped in v0.4 (ProviderClient/Mock +
  doc_url). All proofs mock-only (no net). HANDOFF posture: PR ready, tag
  v0.5.0 is publish gate (IRREVERSIBLE).
- Prior v0.1–v0.4 surfaces unchanged and green; 5-provider matrix intact.

## [0.4.0] - 2026-06-28

### Added
- **Cohere structural rules** (TIGHT v0.4 cut per MAP) — two new `apply_rule` kinds:
  `root_must_be_object` (top-level schema must be `type: object`) and
  `object_min_one_required` (every object schema, including nested, must have
  at least one field in `required`). Implemented as data-driven rules in the
  cohere pack (primary-sourced to docs.cohere.com/docs/structured-outputs).
  New fixture `fixtures/cohere-structural-bad.json`; extended tests cover both
  failure modes + no regression on `portable-good` across all 5 providers.
  No change to CLI surface, core deps remain `[]`, prior surface untouched.

### Notes
- This completes the static Cohere pack surface for the documented structural
  constraints. Rule-pack drift detection, Pydantic, Bedrock/Vertex, and npm/Zod
  ports remain DEFERRED (see MAP). All proofs hermetic (CLI, pytest, ruff, docker).
- v0.1–v0.3 surfaces unchanged and green.

## [0.3.0] - 2026-06-21

### Added
- **Cohere provider rule pack** — 10 hard-error rules for the JSON-Schema keywords
  Cohere structured outputs do not support, taken from Cohere's keyword-support
  table: composition (`allOf`/`oneOf`/`not`), numeric ranges (`minimum`/`maximum`),
  array-length (`minItems`/`maxItems`), string-length (`minLength`/`maxLength`),
  and `uniqueItems` (marked unsupported for both structured-output columns;
  allowed only under regular Tool Use with `strict_tools=False`). Supported
  keywords (`anyOf`, `$ref`/`$def`, `enum`, `const`, `pattern`) are not flagged.
  Every rule is primary-sourced to
  [docs.cohere.com/docs/structured-outputs](https://docs.cohere.com/docs/structured-outputs).
  Regex anchors inside a `pattern` are also unsupported by Cohere, but detecting
  them needs value-inspection (a new rule kind) and is deferred to v0.4.
- **Mistral provider rule pack** (thin) — the strict custom-structured-output
  conventions that are lintable at the schema-node level: `additionalProperties:false`
  required and every property listed in `required`. Mistral's docs enumerate no
  per-keyword unsupported list, so no keyword-blocklist rules were invented; both
  rules are example-derived from the official sample and labelled as such. The
  `strict:true` request flag and the `codestral-mamba` exclusion are API/model-level
  and documented as README notes, not lint rules.
- The provider matrix is now **5** (`openai`, `anthropic`, `gemini`, `mistral`,
  `cohere`); the CI "clean schema passes" contract is extended to all five.

### Notes
- Core package stays **zero-dependency** (`dependencies = []`); the new packs are
  declarative JSON and add no dependency. Both packs reuse the existing rule kinds
  and auto-repair strategies — no new engine logic.
- v0.1 and v0.2 surfaces are unchanged and still green: `lint`/`repair`/`providers`/`demo`,
  the SARIF reporter, and `--live-verify` (mock-default, tri-state, fail-closed).
- Deferred to **v0.4**: Cohere's structural rules (new rule kinds), rule-pack
  drift detection, Bedrock/Vertex packs, a Pydantic source-model mode, and the
  npm/`ajv` + Zod JS ecosystem port.

## [0.2.0] - 2026-06-20

### Added
- **SARIF 2.1.0 output** (`lint --format sarif`) for GitHub code-scanning / the
  Security tab. Maps each finding to a SARIF result (`ruleId`, `level`,
  `message`, JSON-Pointer logical location, `helpUri` from the rule's primary
  source). SARIF is emitted regardless of exit code; a clean schema produces a
  valid run with an empty `results` array. A `--live-verify` provider rejection
  is materialized as a first-class SARIF/JSON result (`<provider>-live-rejection`)
  so a static-pass / live-reject run never emits an empty report while failing CI.
  SARIF artifact URIs are normalized to forward slashes (valid RFC 3986 / Windows
  paths). No new dependency (hand-emitted JSON).
- **`--live-verify`** (`lint --live-verify`): an opt-in mode that confirms a
  schema against each provider through a mockable client and **fails closed** on
  a provider rejection. The default client is a deterministic, network-free MOCK
  (no key required) used by the test suite and the Docker image; a real
  stdlib-HTTP client is used only when the provider's API key is present in the
  environment. Results are tri-state (`confirmed_by_provider`: accepted /
  rejected / abstained); abstaining never fails CI. A `[live]` optional-extra is
  reserved for provider SDKs and adds no dependency today.
- `Finding.confirmed_by_provider` (tri-state) carries the live verdict in the
  JSON/SARIF output; it is `null` on the default static path (backward-compatible).

### Notes
- Core package stays **zero-dependency** (`dependencies = []`); the static lint
  path and the default `--live-verify` (MOCK) path make no network call.
- The three v0.1 providers and the two CI exit-code contracts are unchanged.
  Additional provider packs (Mistral/Cohere/Bedrock/Vertex) and rule-pack drift
  detection are deferred to v0.3.

## [0.1.0] - 2026-06-20

### Added
- `lint` command: statically check a JSON Schema / tool / `response_format`
  against `openai`, `anthropic`, and `gemini` constraint rule packs; non-zero
  exit on errors for CI.
- `repair` command: best-effort, lossiness-flagged provider-valid variant;
  unsafe rewrites reported as `manual_required`.
- `providers` and `demo` commands (`demo` is a hermetic end-to-end proof).
- Declarative, versioned JSON rule packs grounded in cited provider issues.
- Human and JSON reporters; `--strict` to fail on warnings.
- Docker image, GitHub composite Action, and pre-commit hook.

### Hardening (pre-publish adversarial review)
- Fix false positive: a non-object schema carrying a stray `properties` key
  (e.g. `type: array`) is no longer treated as an object by the OpenAI rules.
- Traverse `dependentSchemas` / `dependencies` / `contentSchema` so forbidden
  keywords hidden there are caught (was a false-negative).
- `repair`: flag as lossy when `set_false` overwrites an `additionalProperties`
  subschema; skip nodes already removed by an earlier fix.
- CLI: deeply-nested/hostile schemas exit cleanly (code 2) instead of crashing
  with an uncaught `RecursionError` that looks like a lint failure.
- Gemini rules downgraded to version-sensitive **warnings**: current Gemini 2.5
  supports `anyOf` (Jan 2026) and `additionalProperties` (Nov 2025), so these no
  longer hard-fail CI (use `--strict` to gate). Anthropic pack scoped to the
  strict structured-output surface in its docs.
- GitHub Action: inputs passed via `env:` (data, not code) to prevent shell
  script injection. Added `py.typed`, 3.12/3.13 classifiers, and a tag-triggered
  release workflow (PyPI Trusted Publishing + GHCR).

### Notes
- Zero runtime dependencies (stdlib-only lint path).
