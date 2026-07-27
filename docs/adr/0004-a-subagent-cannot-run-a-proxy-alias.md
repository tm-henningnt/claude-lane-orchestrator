# A Subagent cannot run a proxy Alias

Read the title precisely: a Subagent cannot be *told* to run a proxy Alias. It
can still end up on one, because a Profile maps the four tier names to whatever
it likes, and this record says so below. What a Subagent cannot do is let the
caller choose a specific model.

This record amends ADR 0002. That record gives one reason to use a Lane:
a Subagent's context budget is fixed at 200,000 tokens. There is a
second reason, and it is independent of context.

You choose a tier; the Profile chose the model.

The Agent tool's `model` parameter accepts `sonnet`, `opus`, `haiku` and
`fable`. It accepts no Alias. Those four are tier names, not model identifiers.

Which model each name reaches is set in the Profile's environment, through
`ANTHROPIC_DEFAULT_OPUS_MODEL` and its siblings, and through
`CLAUDE_CODE_SUBAGENT_MODEL` for Subagents specifically. So the same request
gives a different model under a different Profile. Under one pointed straight at
Anthropic, `opus` is a Claude model. Under one pointed at another provider, it is
whatever that Profile maps it to.

A Subagent therefore runs a model the caller did not pick, chosen from four slots
the operator filled in advance. That is the limit: not that the model must be
Claude, but that the caller cannot say which model it is.

## What was measured

2026-07-27. The orchestrating session ran the `main` Profile. That
Profile sets no `ANTHROPIC_BASE_URL`, so it calls Anthropic directly. The
Agent tool in that session offered four model values, each a Claude tier.

A Profile that points at the proxy maps those four tier names to four
Aliases, through `ANTHROPIC_DEFAULT_OPUS_MODEL` and its three siblings.
So a Subagent inside such a Lane can reach a non-Claude model. It reaches
at most the four the Profile names, fixed for the whole process.

## How to choose delivery

Two questions decide it. Either yes means a Lane.

- Does the work need a window above 200,000 tokens? See ADR 0002.
- Does the work need a model the proxy serves under an Alias?

Both no means a Subagent. A Subagent starts warm, inherits the session's
tools and costs no cold start. For focused work it is the better choice.

## Consequences

Cost control needs a Lane. A cheap non-Anthropic model is unreachable
from a Subagent in the orchestrating session, so bulk work that must run
on a free or flat-rate Route is Lane work whatever its size.

The orchestrator declares the Role and chooses the delivery. `lane` does
not dispatch Subagents and does not advise on them. The skill prose
carries the choice.

Re-measure this if Claude Code widens the Agent tool's `model` parameter
to accept an arbitrary string. The whole record turns on that enum.
