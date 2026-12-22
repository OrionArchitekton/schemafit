# schemafit real-world benchmark

**This is a static check against the providers' published rules. No schema was sent
to a provider.**

**Question:** if you take public JSON Schemas written for LLM tools and structured
outputs, how many break a published strict-mode rule of at least one provider?

**Answer (2026-12-21, corrected rules):** of **50 public schemas**, the static check
finds **an error for at least one provider in 45 (90%)** and **nothing for any of the
five in 5**. One rule drives it: 44 leave out `additionalProperties: false`. Full
breakdown:
[RESULTS-2026-12-21.md](RESULTS-2026-12-21.md).

The first static run (2026-06-28, v0.5.0) reported 44 (88%) and 3. Several of its rules
were wrong. It is kept as published in [RESULTS.md](RESULTS.md).

## The corpus

50 schemas, each provenance-linked to a raw source URL in
[sources.tsv](sources.tsv):

- **15** from OpenAI & Anthropic cookbooks / SDK examples (`oa_*`).
- **17** from popular agent frameworks — instructor, langchain, pydantic-ai,
  crewai, guidance, llama-index, lm-format-enforcer (`fw_*`). Some are committed
  JSON; some are `model_json_schema()` of an official example Pydantic model
  (the source URL points at the model definition).
- **18** tool `inputSchema`s from official Model Context Protocol servers (`mcp_*`).

The schema files themselves are **not vendored** here — they belong to their
upstream projects. `sources.tsv` lists every one so you can audit or re-fetch.

## Reproduce

```bash
pip install schemafit
# point it at any directory of *.json schema files (yours, or re-fetched from sources.tsv)
python benchmarks/run.py path/to/schemas/
```

The script prints totals only for a complete run. If a file cannot be read, a provider
result is missing, or two files hold the same schema, it names the files and exits 1. For
the 50 schemas a complete run says `schemas: 50 distinct` and `provider results: 250
completed`.

Each schema is linted with one command — static, offline, no provider calls:

```bash
schemafit lint <schema.json> --provider openai,anthropic,gemini,mistral,cohere --format json
```

## Honesty notes

- **This is a strict-mode number from a static check.** Many of the 50 are ordinary tool schemas that
  were never meant for strict mode. The number does not say they are broken.
- **OpenAI is the firm case.** Its docs say every object must set
  `additionalProperties: false`, and that a strict request with an unsupported
  schema returns an error.
- **Anthropic's 45 rests on one reading.** Its docs say the keyword "must be set to
  `false` for objects" but not what happens when it is left out. The 45 of 50
  headline does not depend on that: 44 come from OpenAI, and the 45th from
  recursion through `$defs`, which Anthropic lists as returning a 400.
- **Mistral and Gemini report warnings, not errors.** Mistral's docs show the
  strict shape in one example without requiring it. Gemini's docs describe the
  flagged keywords as ignored, not rejected.
- **Cohere** lists keywords as unsupported without saying whether the request
  fails.
- Every finding carries a `doc_url`. The corpus is hand-picked, so the percentage
  does not estimate any wider population.
