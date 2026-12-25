# schemafit

**Provider-aware structured-output / JSON-Schema CI linter.** Catch the schema
incompatibilities that make one provider `400` while another succeeds, *before*
they hit production, as a fast, offline CI check.

A strict JSON Schema that follows one provider's rules can `400` on another: a missing
`additionalProperties: false`, a recursive `$defs`, a `minimum` that OpenAI
accepts and Anthropic rejects, a `format` only one of them knows. Other
keywords are accepted and then ignored, such as `minLength` on Anthropic and
Gemini. Finding out at runtime means hand-porting schemas by trial and error.

`schemafit` encodes each provider's documented constraint surface as a
**versioned, declarative rule pack** and lints your schema statically, pointing
at the exact JSON-Pointer path, the keyword, and why, with a non-zero exit code
so CI fails the PR instead of prod.

> Every rule links its source (see
> [`schemafit/rules/`](https://github.com/OrionArchitekton/schemafit/tree/main/schemafit/rules)). An **error** cites the
> provider's own docs or code (a malformed `required` cites the JSON Schema
> reference). A rule with a weaker source is a **warning** and says so. It is **not** a runtime client: it makes no model calls, needs no API
> key, and has **zero runtime dependencies**.

## Try it in 10 seconds (no setup, no API key)

Paste this into a terminal. It needs [uv](https://docs.astral.sh/uv/), whose `uvx`
runs schemafit in a throwaway environment. The schema below is valid for OpenAI
strict mode, but Anthropic rejects one of its keywords:

```bash
echo '{"type":"object","additionalProperties":false,"properties":{"sku":{"type":"string","pattern":"^[A-Z]{3}-[0-9]{4}$"},"qty":{"type":"integer","minimum":1}},"required":["sku","qty"]}' \
  | uvx schemafit lint - --provider openai,anthropic,gemini,mistral,cohere
```

Output of version 0.6.0 (exit code 1, so a CI job fails here). Earlier versions
also report `pattern` as an Anthropic error, which is wrong: Anthropic supports
it. See [CHANGELOG.md](https://github.com/OrionArchitekton/schemafit/blob/main/CHANGELOG.md).

```
[openai] PASS: 0 error(s), 0 warning(s)
[anthropic] FAIL: 1 error(s), 0 warning(s)
  ERROR   #/properties/qty/minimum  (anthropic-no-minimum)
          Anthropic returns a 400 for numerical constraints such as 'minimum'.
          ref: https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules
[gemini] PASS: 0 error(s), 0 warning(s)
[mistral] PASS: 0 error(s), 0 warning(s)
[cohere] FAIL: 1 error(s), 1 warning(s)
  ERROR   #/properties/qty/minimum  (cohere-no-minimum)
          Cohere structured outputs do not support the 'minimum' numeric range keyword.
          ref: https://docs.cohere.com/docs/structured-outputs
  WARNING #/properties/sku/pattern  (cohere-pattern-anchors)
          Cohere lists ^, $, ?= and ?! as not supported inside 'pattern'. The docs do not say whether the request fails.
          ref: https://docs.cohere.com/docs/structured-outputs
```

No uv? `pip install schemafit` (Python 3.11+), then run the same line without
`uvx`. To get a repaired variant, swap `lint ... --provider ...` for
`repair - --provider anthropic`. It prints the fixed schema, then lists each change
with what it costs (`LOSSY`) and each place it left for you with the reason and the
next step (`MANUAL`). **`repair` keeps at least one value that fits today; it does not promise
that every value that fits today still fits.** For example, OpenAI strict mode wants
every property in `required`, so a value that leaves one out no longer fits.

## Benchmark: a static check of 50 public schemas

This is a **static check against the providers' published rules. No schema was sent
to a provider.** It covers **50 public** structured-output and tool schemas from the
OpenAI and Anthropic cookbooks, agent frameworks (instructor, langchain,
pydantic-ai, crewai, and others), and official MCP servers. In that check, **45 of
50 (90%) break at least one provider's strict-mode rules, and 5 have no finding for
any of the five providers.**

One rule drives the number: 44 of the 50 leave out `additionalProperties: false`,
which the published rules for OpenAI strict mode and Anthropic structured outputs
both ask for. Many of these are ordinary tool schemas, including all 18 from MCP
servers, that were never written for strict mode. The static check shows how much
you would have to change to follow the strict-mode rules. It does not show how many
schemas are broken today, or what a provider does with them.

The first run of the same static check (June 2026) reported 44 of 50 with an error
and 3 with no finding. Several rules behind it were wrong, most of all for
Anthropic (6 of 50 then, 45 now) and Mistral (44 errors then, 0 now). Both runs are
kept side by side.

Full breakdown, per-provider numbers, and how to run the static check on your own
schemas: [`benchmarks/`](https://github.com/OrionArchitekton/schemafit/tree/main/benchmarks).

## Why this and not Instructor / BAML / LiteLLM / Vercel AI SDK?

Those are excellent **runtime** clients: they normalize, repair, or constrain a
schema *at call-time*. `schemafit` fills the gap they leave: a **static,
pre-ship CI lint** that fails the build before the schema ever reaches a
provider, over the raw schemas you already ship, with no DSL or codegen buy-in.

## Install

```bash
pip install schemafit     # Python 3.11+, zero runtime dependencies
schemafit demo            # offline self-check; ends with PROOF_OK
```

Other ways to run it:

```bash
uvx schemafit --help                                             # no install (needs uv)
docker run --rm ghcr.io/orionarchitekton/schemafit demo          # container image
pip install "git+https://github.com/OrionArchitekton/schemafit"  # unreleased main branch
```

## Usage

```bash
# Lint one schema against several providers (exit 1 if any error):
schemafit lint my-schema.json --provider openai,anthropic,gemini,mistral,cohere

# Machine-readable output for CI annotations:
schemafit lint my-schema.json --provider anthropic --format json

# SARIF 2.1.0 for GitHub code-scanning / the Security tab:
schemafit lint my-schema.json --provider openai,anthropic --format sarif > schemafit.sarif

# Ask the provider itself (opt-in; without its key in the env, nothing is sent):
schemafit lint my-schema.json --provider openai --live-verify

# Also fail on warnings (e.g. Gemini $ref recursion risk):
schemafit lint my-schema.json --provider gemini --strict

# Fix what can be shown to be safe, and list what each change costs:
schemafit repair my-schema.json --provider anthropic --out fixed.json

# List supported providers / run a hermetic end-to-end proof:
schemafit providers
schemafit demo
```

### When `repair` makes a change

It makes two kinds of change:

- **It drops a constraint** the provider does not take, such as `minimum`: the keyword
  is removed. Values that it ruled out now fit, so check that limit in your own code.
- **It adds what strict modes ask for**, `additionalProperties: false` and names in
  `required`. Fewer values fit.

It makes a change only when it can show that some value still fits: either a value that
fits today still fits once its unlisted keys are left out, or an example of the property
can be worked out from the schema's own keywords. When it cannot decide, it leaves the
place alone and lists it as `MANUAL`, with what you can do about it.

There is no search and no time limit in that decision, but some things always count as
undecided, even if a value exists: a `pattern`, two or more items with `uniqueItems`, an
integer when neither 0 nor a whole number next to a bound fits or when it is written like
`1.0`, several schemas for the same value, and a property with a keyword `repair` does not
know, such as your own `x-...`.

If any `$ref` leads to a place `repair` does not read, such as `components` or another
document, it changes nothing in that schema, because what stands there may depend on any
other part. The same goes for a schema with references and a `$id` below the root (in
draft-04, an `id`), which can change where they lead.

`repair` reads every schema as JSON Schema draft 2020-12, also one without `$schema`. If
`$schema` names draft-04, draft-06, draft-07 or 2019-09, it works out no example from
`prefixItems` or a list in `items`, because those drafts read them differently, and leaves
the property for you. So name your draft in `$schema` if your validator uses another one:
Ajv's default export, for example, reads a schema without `$schema` as draft-07.

`repair` changes nothing in a schema that is not all in one of these five drafts, and says
which `$schema` is the reason. There are two cases:

- A part has a `$schema` that names another draft than the root. A root without `$schema`
  counts as 2020-12.
- A `$schema`, at the root or in a part, is not the address of one of the five drafts, such
  as `https://json-schema.org/draft/2020-12/schema`. That goes for a dialect of your own,
  for draft-03, and for `http://json-schema.org/schema#`, which names no draft.

## Use in CI

GitHub Actions (this repo ships a composite action):

```yaml
- uses: OrionArchitekton/schemafit@v0.6.0
  with:
    schema: schemas/tool.json
    providers: openai,anthropic,gemini
```

Or directly / as a pre-commit hook (`.pre-commit-hooks.yaml` is included):

```yaml
- repo: https://github.com/OrionArchitekton/schemafit
  rev: v0.6.0
  hooks:
    - id: schemafit
      args: ["--provider", "openai,anthropic,gemini"]
      files: '^schemas/.*\.json$'   # scope to YOUR LLM schemas, not every .json
```

> Scope the hook with `files:` to the directory holding your LLM schemas; the
> default `types: [json]` would otherwise lint every JSON file in the repo
> (`package.json`, `tsconfig.json`, lockfiles), which are not LLM schemas.

## GitHub code-scanning (SARIF)

`--format sarif` emits [SARIF 2.1.0](https://sarifweb.azurewebsites.net/) so lint
findings show up as annotations in the **Security → Code scanning** tab, with the
exact JSON-Pointer path, the rule id, and the primary-source `helpUri`. SARIF is
written to stdout regardless of the exit code, so code-scanning still ingests the
artifact even when the gate fails (a clean schema produces a valid run with an
empty `results` array, which clears stale alerts):

```yaml
- run: schemafit lint schemas/*.json --provider openai,anthropic,gemini --format sarif > schemafit.sarif
  continue-on-error: true            # let code-scanning ingest the report
- uses: github/codeql-action/upload-sarif@v3
  with:
    sarif_file: schemafit.sarif
```

## Live verification (`--live-verify`, opt-in)

With a provider's key in the environment, `--live-verify` sends that provider one small
request that carries your schema and reports what came back. Without a key it sends
nothing, and says so.

- **Real call**: only when the provider's key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
  `GEMINI_API_KEY`) is in the environment. Real calls use the standard library (no new
  dependency); the `[live]` extra is reserved for optional provider SDKs.
- **No key**: a mock client stands in. It asks nobody, so it confirms nothing and
  refuses nothing, and the exit code is that of the static check. Mistral and Cohere have
  no real client here, so they always get the mock.

| What happened | `verdict` | `confirmed_by_provider` | Exit code |
|---|---|---|---|
| The provider accepted the request | `accepted` | `true` | that of the static check |
| The provider refused the schema | `rejected` | `false` | 1 |
| The provider refused the request (`400`), and its answer does not name the schema as the cause or could not be read | `request_error` | `null` | 1 |
| No answer about the request: auth, quota, server or network error | `abstained` | `null` | that of the static check |
| No key, or no real client for this provider: nothing was sent | `not_sent` | `null` | that of the static check |

Each provider's entry in the JSON output says who was asked:

```json
"confirmed_by_provider": null,
"live_verify": {
  "client": "mock",
  "detail": "no request was sent to openai: OPENAI_API_KEY is not set",
  "verdict": "not_sent"
}
```

SARIF has the same block per file and provider in the run's `properties.live_verify`, and
the terminal prints a `LIVE-VERIFY` line. `confirmed_by_provider` is about the whole
schema. On a finding it repeats that value and does not confirm that one rule.

A refusal is also a finding: `<provider>-live-rejection`, or `<provider>-drift` if the
static check had found no error. A request error is the finding `<provider>-request-error`
with the provider's message.

**When a `400` counts as a refusal of the schema.** Only if the answer says so in a way
the provider documents. In doubt it is a request error, so read the message.

- **OpenAI**: the error code is `invalid_json_schema`, as in the
  [structured outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs).
  The guide shows it for the Responses API; the request here uses Chat Completions. If the
  code is missing there, you get a request error. The type `invalid_request_error`
  [does not identify the cause](https://developers.openai.com/api/docs/guides/error-codes).
- **Gemini**: the error details name a field inside the schema, in Google's standard
  [`BadRequest`](https://github.com/googleapis/googleapis/blob/master/google/rpc/error_details.proto)
  format. Gemini's own pages do not say how to recognize a refused schema, and
  [an invalid API key](https://aistudio.google.com/docs/api-errors?generate-content=true)
  gets the same `400 INVALID_ARGUMENT`.
- **Anthropic**: never. Its docs give no way for a program to tell a refused schema from
  another bad request or a [spend limit](https://platform.claude.com/docs/en/api/errors),
  and the [API reference](https://platform.claude.com/docs/en/api/$shared) says not to
  match on the message. So for Anthropic every `400` is a request error, and
  `confirmed_by_provider` is never `false`.

**What an accepted request proves.** That one request with your schema was accepted, for
one model, at that moment. The schema goes where the rules apply: a strict `json_schema`
response format for OpenAI, a tool with
[`strict: true`](https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use)
for Anthropic, `responseJsonSchema` for Gemini.

**What it does not prove.**

- That the provider enforces every keyword. Some are accepted and then ignored.
- That another model agrees. Set `SCHEMAFIT_OPENAI_MODEL`,
  `SCHEMAFIT_ANTHROPIC_MODEL` or `SCHEMAFIT_GEMINI_MODEL` to the model you use.
- That the output will be right. Only the answer to the request is read, not the output.

> Never commit an API key. The real path reads keys only from the environment and
> never echoes their value. Leave `--live-verify` out of default CI.

## Supported providers

| Provider | Checks (grounded in) |
|---|---|
| `openai` | Strict mode (`strict: true`). Errors: `additionalProperties: false` and every property in `required`; root must be an object and not `anyOf`; no `oneOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`; no `format` outside the documented nine; no `uniqueItems: true`. Warning: `default` (the guide does not say, and reports conflict). ([docs](https://developers.openai.com/api/docs/guides/structured-outputs#supported-schemas)) |
| `anthropic` | JSON outputs and strict tool use, which share one set of limits; tools without `strict: true` do not follow them. Errors: `additionalProperties: false` required on every object; no `minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`/`multipleOf`; no `maxItems`/`uniqueItems`, and `minItems` only as 0 or 1; no `oneOf` or `not`; no `anyOf` beside `type` or `properties`; no conflicting or nested `allOf`; only scalars in `enum` and `const`; no external `$ref`; no recursion through `$defs`; `format` only from the documented ten; `pattern` without backreferences, lookarounds or `\b`. Warnings: `minLength`/`maxLength` (accepted, not enforced), `anyOf` beside other structural keywords (inferred), loops outside `$defs`, `nullable`, and `minProperties`/`maxProperties` (not in the docs). ([docs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules)) |
| `gemini` | JSON Schema mode. **Warnings only**, because the docs describe these as ignored, not rejected: `minLength`, `maxLength`, `minProperties`, `maxProperties`, `uniqueItems`, `contains`, `minContains`, `maxContains`, `allOf`; `anyOf` or `oneOf` beside `type`; `oneOf` (treated like `anyOf`); recursive `$ref` (supported, with advice). Use `--strict` to gate on them. ([docs](https://aistudio.google.com/docs/structured-output#json-schema-support)) |
| `mistral` | **Warnings only.** Mistral's docs give one strict example and no list of required or rejected keywords. The two rules (`additionalProperties: false`, every property in `required`) copy that example. ([docs](https://docs.mistral.ai/inference/conversations/structured-output/custom)) |
| `cohere` | Structured Outputs for JSON and for tools with `strict_tools=True`. Errors: root must be `type: object`; every object needs at least one `required` field; no `allOf`/`oneOf`/`not`, `minimum`/`maximum`, `minItems`/`maxItems`, `minLength`/`maxLength`, `uniqueItems`. Warnings: `^`, `$` and lookarounds inside `pattern`; `format` outside `date-time`, `uuid`, `date`, `time`. The docs call the keywords unsupported but do not say whether the request fails or the keyword is ignored. ([docs](https://docs.cohere.com/docs/structured-outputs)) |

One check is the same for all five, and always an error: `required` must be a list
of property names ([reference](https://json-schema.org/understanding-json-schema/reference/object#required)).

Not checked: size and complexity limits (property counts, nesting depth, enum
size, strict tools per request), the extra limits on OpenAI fine-tuned models, and
unknown keywords. Anthropic models later than Claude 5.5 reject most keywords that
are not part of JSON Schema; only `nullable` is checked.

## Exit codes

| code | meaning |
|---|---|
| `0` | no errors (warnings allowed unless `--strict`) |
| `1` | at least one error (CI fail); with `--live-verify` also a `400` from the provider |
| `2` | bad input (unreadable, not UTF-8 or invalid JSON) |

## Scope and roadmap

In scope now: the `lint` + `repair` core, **five** provider rule packs
(OpenAI, Anthropic, Gemini, Mistral, Cohere), human/JSON **and SARIF 2.1.0**
reporters, an opt-in **`--live-verify`** confirmation mode, Docker image,
GitHub Action, pre-commit hook.

Shipped in **v0.2**: SARIF output for GitHub code-scanning; the `--live-verify`
opt-in mode (key-gated real calls, fail-closed; without a key nothing is sent).

Shipped in **v0.3**: the **Mistral** and **Cohere** provider rule packs (provider
matrix 3 → 5), both static, network-free, and core-dependency-free.

Shipped in **v0.4**: Cohere structural rules (top-level must be object + every
object ≥1 `required` field) via two new `apply_rule` kinds; primary-sourced,
static, no net, core-deps unchanged.

Shipped in **v0.5**: rule-pack **drift detection** on the `--live-verify` path. If a
provider refuses a schema that the static check passed, the output has a `*-drift`
finding. Until 0.6.0 the mock could produce one without asking any provider. Since 0.6.0
it takes a real answer from OpenAI or Gemini that names the schema.

Deferred (vNext): Bedrock/Vertex packs; a `pydantic` source-model auto-fix mode;
and an npm/`ajv` + Zod port.

## License

MIT © 2026 Dan Mercede
