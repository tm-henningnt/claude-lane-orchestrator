# Two levers widen a Lane, and one of them must move in a pair

A Lane budgets 200,000 tokens by default, whatever window the Route
reports. Two levers change that number. A third looks like a lever and
does nothing.

- The Wide Alias. Guidance names it per Route in `wide_alias`. It yields
  1,000,000 tokens and keeps compaction.
- `DISABLE_COMPACT` together with `CLAUDE_CODE_MAX_CONTEXT_TOKENS`. This
  pair yields the number you state and removes compaction.
- `CLAUDE_CODE_MAX_CONTEXT_TOKENS` alone. This does nothing.

## How the window became readable

`claude -p --output-format json` reports
`modelUsage.<alias>.contextWindow`. That field states the budget Claude
Code applied. So a width claim is now a cheap assertion. It no longer
needs the behavioural test ADR 0002 describes.

## What was measured

2026-07-27. One Profile at the proxy. One prompt of ten tokens.

Alias names are redacted here. Which provider served a Route is not the
point of the record, and an Alias names a subscription. The numbers are
the point.

The Route `claude-<provider>-<model-500k>` reports
`context_tokens: 500000` and no Wide Alias.

| Alias | Environment | contextWindow |
| --- | --- | --- |
| `claude-<provider>-<model-500k>` | none | 200,000 |
| `claude-<provider>-<model-500k>` | `MAX_CONTEXT_TOKENS=500000` | 200,000 |
| `claude-<provider>-<model-500k>` | `AUTO_COMPACT_WINDOW=500000` | 200,000 |
| `claude-<provider>-<model-500k>` | `DISABLE_COMPACT=1` and `MAX_CONTEXT_TOKENS=500000` | 500,000 |
| `claude-<provider>-<model-1m>[1m]` | none | 1,000,000 |

The environment reached the process. `aimux run` spawns with
`env: { ...process.env, ...params.env }`, and the Profile's `.env` names
neither variable, so neither was overwritten.

The precondition is documented behaviour, not a guess.
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` is "only applied when `DISABLE_COMPACT`
is set". The measurement agrees with that text.

## Warning: never set the override alone

`CLAUDE_CODE_MAX_CONTEXT_TOKENS` without `DISABLE_COMPACT` is silent. The
call succeeds, the window stays 200,000, and nothing reports the loss. A
tool that sets it alone would claim a width it did not get.

So `lane` sets the two together or sets neither. This rule is the reason
selection belongs in a program. A pair of variables that must move
together is what prose forgets.

## Which lever a Role gets

1. The Route has a Wide Alias. Dispatch to it. Keep compaction. This is
   the best case, so prefer it always.
2. The Route has no Wide Alias, reports more than 200,000 tokens, and the
   Role is a Single-Pass Role. Dispatch to the plain Alias. Set the pair.
3. Anything else. Dispatch to the plain Alias at 200,000 tokens.

Rule 2 needs the Role to be single-pass because the pair removes
compaction. A planner reads once and answers once, so compaction would
only shred the input the Briefing depends on. An implementer runs many
turns and needs compaction to survive; disabling it moves the failure to
a later and more expensive turn.

## What compaction-off changes about failure

A Lane with compaction disabled cannot thrash. It fails as a provider
refusal, which names the context window. That is the clearer of the two
failures, so rule 2 improves diagnosis as well as width.

A Route can also report more than the provider honours. Then the refusal
arrives at the stated number instead of the claimed one. It still names
the window, so it still diagnoses itself.

## What stays unmeasured

Whether the pair works for a Claude-native model. Every measurement here
used a proxied non-Claude Alias.

Whether a provider honours a `context_tokens` above 200,000 on a Route
with no Wide Alias. The refusal is loud, so this is safe to discover in
use.

## Consequences

`--needs-width` filters on the ability to hold a number. A Wide Alias
satisfies it. A Single-Pass Role with a large `context_tokens` satisfies
it. A plain Alias on an iterative Role does not.

`lane` records `contextWindow` from every Attempt. A width claim is then
evidence, not intent.

`lane` never writes either variable into a Profile. The pair is safe for
one process because a Lane pins one model. It is unsafe for a Profile,
which names four tiers of different sizes.
