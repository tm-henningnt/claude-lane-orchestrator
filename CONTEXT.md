# claude-lane-orchestrator

Picks a model per role and dispatches the work, inside the Claude Code
harness.

## Language

### The two ways to hand work out

**Subagent**:
A worker in the orchestrator's own process, reached through the Agent
tool. Its context budget is 200,000 tokens whatever model it runs, so it
suits focused work on a small input. It inherits the session's tools and
returns text.
_Avoid_: agent, worker, child (each is used for a Lane too)

**Lane**:
A separate Claude Code process, launched under one Profile, carrying its
own model, credential and context budget. The only way to use a window
wider than a Subagent's. It starts with no conversation context, so it
must be briefed.
_Avoid_: external subagent, simulated subagent, worker, session

**Profile**:
The isolated environment a Lane runs in: one configuration directory, one
credential, one set of model variables. `aimux` manages these, and its
`private` list is what makes a Profile's `.env` its own rather than
shared.
_Avoid_: config, environment, account

**Dispatch**:
One launch of one Lane or one Subagent, with one Briefing, returning one
Result. A Dispatch is never resumed; a follow-up is a second Dispatch.
_Avoid_: call, run, job

### What a Dispatch carries

**Briefing**:
The self-contained instruction a Dispatch receives. No conversation
context reaches a Lane, so the Briefing states the goal, the files in
scope, the acceptance command and what to report. A wide window earns
nothing behind a thin Briefing.
_Avoid_: prompt, task, instructions

**Result**:
What a Dispatch returns as text. It is a claim, never evidence. The
Artifact is the evidence.
_Avoid_: output, answer, response

**Artifact**:
What a Dispatch actually changed or produced: the `git diff`, the written
files, the re-run of the acceptance command. Judged instead of the
Result, because a Dispatch can report success on a check that proves
nothing.
_Avoid_: output, deliverable

### Choosing who does the work

**Role**:
What a Dispatch is for: planner, orchestrator, implementer, reviewer. A
Role decides the quality axis to ask Guidance for, and whether the work
needs a Lane or a Subagent.
_Avoid_: agent type, persona, job

**Role Map**:
The operator's declaration of which axis and which delivery each Role
uses. It names no model. A model is resolved per Dispatch from Guidance,
so the Map cannot go stale when a provider changes.
_Avoid_: model map, routing table, config

**Guidance**:
The sibling project's answer to "which model should I use", read as JSON
from `litellm-maintainer guidance`. The only contract between the two
projects — see ADR 0001. Authoritative for what is callable, what it
costs and how wide its window is.
_Avoid_: catalogue, registry, model list

**Wide Alias**:
The Alias that yields a model's full context window in a
name-reading harness. Distinct from the Alias that merely names the
model: the sibling project calls it a Client-Facing Variant and marks it
with a suffix. Dispatch a Lane to the plain Alias and the window is
200,000 whatever Guidance stated.
_Avoid_: 1m alias, variant, suffix

### How a Dispatch fails

**Thrashing**:
A Subagent fed more than its budget. Claude Code reports
`Autocompact is thrashing: the context refilled to the limit within 3
turns of the previous compact`. It names a reading strategy as the cause
and is wrong to: the work belongs in a Lane. Distinct from a provider
refusing an oversized request, which names the context window.
_Avoid_: context overflow, compaction, out of memory

**Cold Result**:
A Result returned fast with no tool calls. It means the Dispatch did not
do the work, whatever the text claims. Re-dispatch with an explicit
instruction to use its tools.
_Avoid_: empty response, failure
