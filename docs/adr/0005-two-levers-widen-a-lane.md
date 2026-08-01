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

A Lane's result document reports `modelUsage.<alias>.contextWindow`. That
field states the budget Claude Code applied. So a width claim is now a
cheap assertion. It no longer needs the behavioural test ADR 0002
describes.

The document arrived from `--output-format json` when this was measured.
Since ADR 0011 a Lane streams, and the same document is the stream's final
`result` event. The field and the claim are unchanged.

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
   This works only for a model id the harness does not recognise. See the
   amendment, and ADR 0007 for a direct Profile's models.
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

## Amendment, measured 2026-07-27 with real oversized input

The measurements above used a ten-token prompt. They proved which budget
the harness applied. They did not prove a Lane holds a large input. Three
runs closed that, and one of them changed a rule.

The input was a 1,195,364-byte file, about 299,000 tokens. Each run asked
the Lane to read the whole file with the Read tool and report its final
line.

| Run | Alias | Environment | contextWindow | Outcome |
| --- | --- | --- | --- | --- |
| A | mid-band, no Wide Alias | the pair, at 500,000 | 500,000 | correct answer, 3 turns, no thrashing |
| B | the same Alias | none | 200,000 | correct answer, 3 turns, no thrashing |
| C | a Claude-native model | the pair, at 900,000 | 200,000 | the pair did nothing |

### The pair holds a large input

Run A confirms rule 2. A Lane with compaction disabled budgeted 500,000
tokens and held a 299,000-token read. It did not thrash. So the middle band
is genuinely reachable.

### The pair does not widen a Claude-native model

Run C answers the open question, and the answer is no. The window stayed at
200,000 with the pair set to 900,000.

The likely cause is that the harness knows a Claude model's real window and
clamps the override to it. It cannot know a proxied Alias, so there the
override applies.

So rule 2 is for a model id the harness does not recognise. A model it
recognises needs the `[1m]` suffix. ADR 0007 later extended rule 2 to a
direct Profile's declared models, which the harness may not recognise
either; the same test decides.

### Warning: run B did not need the width, and neither do many reads

Run B completed the same task inside 200,000 tokens. That is not a
contradiction. Reading a file to report its last line is chunkable: the
Lane reads in pieces, compaction discards the early pieces, and only the
last piece matters.

So this pair of runs proves the lever changes the budget. It does not prove
the wider budget was needed. A width requirement is only real when the work
needs the whole input at one time, such as a comparison across a large diff
or a count over a whole repository.

Read `needs_width` as "this work needs the input present at once", not as
"this work reads a lot". A chunkable read is narrow work.

## Amendment 2, measured 2026-07-27: width buys latency, not capability

Run B left one question: how much a task that needs the whole input at once
gains from the wider budget. This measures it.

The task was built to resist chunking. A 1,344,125-byte file, about 336,000
tokens, holds 16,000 records. Eight of them form a chain: each names the next
by number, and the last carries a payload. Following the chain needs lookups
spread across the whole file. The Lane was allowed the Read tool only, so it
could not search.

Two runs of each configuration, same task, same Route.

| Run | Window | Turns | Duration | Cost | Correct |
| --- | --- | --- | --- | --- | --- |
| 1 narrow | 200,000 | 11 | 41 s | 0.79 | yes |
| 1 wide | 500,000 | 11 | 27 s | 0.38 | yes |
| 2 narrow | 200,000 | 11 | 39 s | 0.37 | yes |
| 2 wide | 500,000 | 11 | 25 s | 0.38 | yes |

### The narrow Lane solved it every time

That is the finding that matters. A task built to need the whole file at once
succeeded at 200,000 tokens, twice. A file can be read again, so the Lane
re-read instead of holding. Width was never needed for the work to be
possible.

### Latency improves, and it is the only reliable gain

The wide Lane finished in about 26 seconds against about 40. That held in
both runs, so roughly a third faster.

### Warning: do not claim a cost saving

Run 1 looks like a halving and run 2 shows no difference. One narrow run cost
0.79 and the other 0.37, for identical work. So the wide window did not lower
the mean cost in two runs; it removed one expensive outlier, which a
compaction pass explains. Two runs cannot separate a lower mean from a
narrower spread. Do not state a cost saving from this data.

### Consequence: `needs_width` should be rare

Width is a latency lever for file-shaped work, not a capability lever. It
also costs reach: 17 of 62 callable Routes carry a Wide Alias, so requiring
width discards most of the candidates and makes `no_route` more likely.

So set `needs_width` only when the input cannot be read again — when it
arrives in the conversation rather than from disk. For work that reads files,
leave it false and accept the slower Attempt.

## Amendment 3, measured 2026-07-27: the budget is a compaction threshold

The window a Lane reports is not a cap on what it sends. It is the point at
which the harness compacts.

The test put the input in the prompt rather than in a file, because a file can
be read again and a conversation cannot. A 1,394,235-byte ledger, about
348,000 tokens, went to the Lane on stdin. One entry deep inside carried a
marker. The Lane had to report that marker, with no file to read.

| Window reported | Input tokens sent | Turns | Result | Cost |
| --- | --- | --- | --- | --- |
| 200,000 | 416,088 | 1 | correct | 2.08 |

The Lane sent 416,088 input tokens while reporting a 200,000-token window,
and answered correctly.

### Read `contextWindow` correctly

That field states when the harness will compact. It does not state a limit on
one request. Nothing compacts on the first turn, because no earlier turn
exists to summarise, so the whole prompt goes to the provider. The provider's
own limit is what refuses an oversized first turn, and this Route accepted
416,088 tokens.

So a single large prompt does not need a width lever. The lever governs a
conversation that grows over many turns, not one big first turn.

### Warning: this raises the cost of a careless Briefing

That one turn cost 2.08, against about 0.38 for the same answer found by
reading a file. A Briefing that inlines a large body pays for every token of
it, at once, with no cache to amortise it. Put a large input in a file and
name the file in the Briefing.

### What did not run

The same test with the pair set. The Route's monthly quota ended before that
arm ran, so this amendment is one measurement, not a comparison. The narrow
result alone answers the question that was open: an in-conversation prompt
does not need the wider budget to succeed.

## What stays unmeasured

Whether a provider honours a `context_tokens` above 200,000 on a Route
with no Wide Alias. The refusal is loud, so this is safe to discover in
use.

How much a wide window helps an in-conversation prompt. Amendment 3 measures
the narrow case only. The wide arm did not run, because the Route's quota
ended first.

## Consequences

`--needs-width` filters on the ability to hold a number. A Wide Alias
satisfies it. A Single-Pass Role with a large `context_tokens` satisfies
it. A plain Alias on an iterative Role does not.

`lane` records `contextWindow` from every Attempt. A width claim is then
evidence, not intent.

Selection cannot apply run C's finding in advance. Telling a Claude-native
model from a proxied one means reading a model name, and ADR 0001 forbids
that. Guidance states no field for it either.

So `lane` detects the case after the fact instead. It compares the observed
`contextWindow` with the window the Route claimed, and reports a width
shortfall as advice. The Attempt still runs, and the operator learns the
lever did nothing rather than believing a width they never had.

Closing this in advance needs a Guidance field naming whether the harness
already knows a Route's model. That is the sibling project's call, and this
project must not guess it from a name.

`lane` never writes either variable into a Profile. The pair is safe for
one process because a Lane pins one model. It is unsafe for a Profile,
which names four tiers of different sizes.
