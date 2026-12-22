# Show HN draft: schemafit

Status: DRAFT for Dan to edit and post. Planned for Wed Oct 28, 2026.
Not posted anywhere.

## Title (chosen; 77 chars, HN limit is 80)

Show HN: Schemafit, check LLM JSON schemas against providers' published rules

Alternates (not used):

- Show HN: Schemafit, a static check of LLM tool schemas for your CI (66)
- Show HN: Lint your LLM tool schemas against OpenAI, Anthropic, Gemini rules (75)

URL: https://github.com/OrionArchitekton/schemafit

## First comment

I kept hitting the same bug: a JSON schema for structured output or a tool
definition works on one provider and returns a 400 on another. OpenAI strict
mode wants `additionalProperties: false` and every property in `required`.
Anthropic's structured outputs want the same `additionalProperties: false`, and
their docs list `minimum`, `oneOf` and recursive `$defs` as errors. Cohere lists
`oneOf` and length limits as unsupported. You find out when the request fails.

schemafit is a small CLI that checks a schema against each provider's documented
rules before you ship it. It prints the JSON Pointer path, the keyword, and a
link to the doc or issue the rule came from, and exits 1 so CI fails. It is
offline, needs no API key, and has no runtime dependencies. It also does SARIF
output, a GitHub Action, a pre-commit hook, and a best-effort `repair` command.

Try it without installing anything (needs uv):

    echo '{"type":"object","additionalProperties":false,"properties":{"sku":{"type":"string","pattern":"^[A-Z]{3}-[0-9]{4}$"},"qty":{"type":"integer","minimum":1}},"required":["sku","qty"]}' | uvx schemafit lint - --provider openai,anthropic,gemini,mistral,cohere

The check finds nothing against the OpenAI, Gemini and Mistral rules, and one error
each for Anthropic and Cohere (`minimum`).

I ran the same static check over 50 public schemas from cookbooks, agent frameworks,
and MCP servers. It compares them with the published rules; I sent none of them to a
provider. 45 break a strict-mode rule of at least one provider, mostly a missing
`additionalProperties: false`. If you use neither OpenAI strict mode nor Anthropic
structured outputs, the number that matters is Cohere: the check finds an error in
13 of the 50. The list of sources and the script are in `benchmarks/`.

Limits I know about: the rules are static, so they lag when a provider changes
its docs. Gemini's rules are warnings only, because its schema support changed
several times in the last year. The Mistral pack is thin because Mistral's docs
don't list unsupported keywords. There is an opt-in `--live-verify` mode that
sends one real request when you have a key. Without a key it sends nothing and
says so. When a request fails, it blames the schema only if the provider's answer
does. Anthropic's doesn't in a way a program can rely on, so there you read the
message.

I'd like to hear about provider rules I've missed or got wrong, especially for
Bedrock and Vertex, which aren't covered yet.

## Pre-post checklist

- [ ] v0.6.0 tagged and on PyPI, so the README demo output matches `uvx schemafit`
- [ ] Re-run the demo command above from a clean shell on post day
- [ ] Re-check the Anthropic and Gemini rules against current provider docs
- [ ] Be around for the first two hours to answer comments
