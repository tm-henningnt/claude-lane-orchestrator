# A Subagent cannot be widened, so a Lane is the mechanism

A Subagent's context budget is 200,000 tokens. It does not follow the
model the Subagent runs, and no setting moves it. Work that needs a wider
window goes to a Lane. That is not a workaround; it is the only mechanism.

## What was measured

2026-07-27. A Lane running `claude-opus-5[1m]` spawned a custom subagent,
defined inline with `claude -p --agents`, pinned to
`claude-openrouter-nemotron-3-ultra-550b-a55b-free[1m]`. The proxy reports
that Alias at 1,000,000 input tokens. The Subagent was asked to read a
303,237-token file with the Read tool alone and report its final line.

It died:

```
Agent terminated early due to an API error: Autocompact is thrashing: the
context refilled to the limit within 3 turns of the previous compact, 3
times in a row.
```

A 1,000,000-token window holds 303,237 tokens without compacting once.

Three settings were ruled out. The operator's `qlaude` Profile sets
`CLAUDE_CODE_MAX_CONTEXT_TOKENS=983616` and
`CLAUDE_CODE_SUBAGENT_MODEL=qwen3.7-max`, and its Subagents still budget
200,000. This run additionally pinned the model per Subagent through
`--agents`, with the same outcome.

## Read Thrashing correctly

The error names a reading strategy as the cause and advises smaller
chunks. That advice is wrong for this case, and following it wastes the
next hour: the input genuinely does not fit, so smaller chunks only reach
the same limit more slowly.

Thrashing means the work belongs in a Lane.

Distinguish it from a provider refusing an oversized request. That refusal
names the context window and comes from the provider. Thrashing comes from
the harness and names compaction.

## Consequences

A Role that must hold a large input is a Lane Role. Planning against a
whole repository, auditing a long log, and reviewing a very large diff are
Lane work. A focused edit and an ordinary review are Subagent work, and
200,000 tokens is genuinely enough for them.

A Lane costs a cold start. It carries no conversation context, so a
Briefing must be written for it. Budget that cost when choosing between a
Subagent and a Lane: below roughly 200,000 tokens of input, a Subagent is
both cheaper and simpler.

Re-measure this if Claude Code changes. The number is a harness behaviour,
not a published contract, so it can move without notice. The test in this
record is cheap to repeat: a free wide Alias and one oversized file.
