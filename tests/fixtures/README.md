# Fixtures

Captured documents. Tests feed these in and assert on what comes out.

## Warning: Alias names are redacted here

An Alias names a subscription, and this repository becomes public. So every
fixture uses placeholder Aliases of the form
`claude-<provider-x>-<model-y>`. The schema, the field names and the
numbers are real. Only the identifiers are not.

Never replace a fixture with unredacted output from a live tool.

## The documents

`guidance-coding.json` — one real Guidance answer at `schema_version: 2`,
redacted. It covers all three width states, so one document exercises the
whole width table:

- Routes with a `wide_alias`.
- Routes above 200,000 input tokens with no `wide_alias`, which is the
  middle band. These are the Routes that lie: they state a window an Alias
  cannot deliver.
- Routes at or below 200,000 input tokens.

`guidance-unsupported-schema.json` — the same shape with a
`schema_version` this tool does not know. It must raise, never guess.

`lane/` — one harness output document per Attempt class: success, provider
refusal, cold result, thrashing, permission denial, and a truncated
document. Each is what `claude -p --output-format json` really prints.
