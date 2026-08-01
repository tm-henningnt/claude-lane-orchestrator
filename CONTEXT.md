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
credential, one set of model variables. A Profile must be authenticated
before a Lane can use it, and that authentication is not portable — a
copied configuration directory reports `Not logged in`. So a Profile is
created once, by hand, and never at dispatch time.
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
What a Dispatch is for, named after the work rather than after the way a
model is chosen. A planner plans; a reviewer reviews. A Role decides the
quality axis to ask Guidance for, whether the work needs width, and whether
compaction may be disabled.

The operator declares the set, and `lane` validates no Role name. So the
Roles in one Role Map are that operator's work, and another operator has
different ones. A Role also carries the invariants of its work, such as a
capability the work cannot proceed without. See ADR 0010.

The orchestrator is not a Role, because nothing dispatches it.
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

**Route**:
One way to reach one model, as Guidance states it. A model usually has
several, and Guidance orders them cheapest first, so that order is also the
failover order. Guidance owns this word; we read it and never rename it.
_Avoid_: option, path, endpoint, entitlement

**Candidate**:
A Route that survived Selection for one Role, paired with the Alias to
dispatch to and the environment to add. One Attempt uses one Candidate.
_Avoid_: choice, pick, selection

**Cost Basis**:
What a Route costs, as Guidance states it: `free`, `flat_rate`, `metered`,
`passthrough` or `unknown`. This is the only place money is decided. An
Entitlement is not a Cost Basis: Guidance uses `entitlement` for how an
allowance is held, such as a shared pool, so that word says nothing about
price. Never write "entitlement" when the question is cost.
_Avoid_: entitlement, tier, price, plan

**Allowance**:
The credential a draw bills to. It is identified by the credential, never by
the provider: two subscriptions with one vendor are two Allowances, and one
running dry says nothing about the other. This is the unit of scarcity when
every paid Route is flat-rate, because the limit is the Reading per credential
rather than money.

Guidance names it per Route in `allowance_id`. Where it states none, `lane`
falls back to `provider_id` and reports the fallback in `allowance_source`. Read
those two fields together, never the key alone: a key from `provider_id` names a
provider, so it collapses every declared Route into one bucket. See ADR 0008.
_Avoid_: provider, account, pool, entitlement, credential

**Reading**:
One report of how drawn an Allowance is, as a source the operator mapped by
hand measured it. Guidance states it per Route, in `headroom`, with an
optional scale label in `tier`; print the label verbatim and rank nothing by
it. A Reading is never the remainder: it lags, it reserves nothing, and its
absence means unknown rather than free. Read the Route's figure, never the
Allowance's, because a Route capped inside a Sub-allowance reports the worse
of the two windows. See ADR 0009.
_Avoid_: quota, budget, remaining, capacity, usage

**Billed Draw**:
A draw that becomes an invoice: a Route whose Cost Basis is `metered`,
`passthrough` or `unknown`. Only a Billed Draw is money, so only a Billed
Draw is compared against a spend ceiling. A `passthrough` Route on a
subscription is counted here and should not be, and `lane` cannot tell:
a Cost Basis describes the Offering and never the caller's own plan. So
the figure is conservative rather than exact. See ADR 0013.
_Avoid_: cost, spend, charge

**Reference Burn**:
A draw against an allowance already paid for: a Route whose Cost Basis is
`free` or `flat_rate`. Its figure is a burn rate and never a bill. Report
it per Allowance and per Cost Basis, in the units it arrived in. Never add
a Reference Burn to a Billed Draw. Never render one against a currency
ceiling. A subscription night reads as a four-figure invoice that way.

`rate_is_list_price` states the same split and is derived from Cost Basis,
so the two never disagree. Read either; never treat them as two facts.
_Avoid_: cost, spend, notional cost, list price

**Wide Alias**:
The Alias that yields a model's full context window in a name-reading
harness. Guidance names it per Route in the `wide_alias` field. Distinct
from the Alias that merely names the model: dispatch a Lane to the plain
Alias and the window is 200,000 whatever Guidance stated. A Route can
report a large `context_tokens` and no Wide Alias. Read those two fields
together, never `context_tokens` alone.
_Avoid_: 1m alias, variant, suffix

### How a Dispatch fails

**Thrashing**:
A Subagent fed more than its budget. Claude Code reports
`Autocompact is thrashing: the context refilled to the limit within 3
turns of the previous compact`. It names a reading strategy as the cause
and is wrong to: the work belongs in a Lane. Distinct from a provider
refusing an oversized request, which names the context window. A Lane
with compaction disabled cannot thrash, so it fails as a provider
refusal instead. That refusal is the clearer failure.
_Avoid_: context overflow, compaction, out of memory

**Withdrawn Route**:
A Route that Guidance offered earlier and does not offer now. It withdraws
in one of three shapes, and they do not mean the same thing.

Guidance still lists it and marks it unavailable, with a reason. Only
`quota_exhausted` carries a `refills_at`, so only that shape states when it
returns. A `gateway_error` or a `timeout` is transient and may answer on the
next read.

Guidance still lists the model and reports it not callable now.

The Alias is gone from the proxy, so no row names it at all. Only
`client_advisory.removed_last_run` names it. Selection cannot see this shape,
because there is nothing to filter; a Dispatch simply resolves to a different
Route. That is safe for the Dispatch and invisible to the plan behind it.
_Avoid_: removed entitlement, dead route, disabled model

**Gone Model**:
A model a caller named that Guidance no longer offers a callable Route
for. The world changed under the Dispatch: the Route withdrew, or the
proxy stopped serving the Alias. A named chain drops a Gone Model, names
the drop, and walks the rest, because a Gone Model is the event a chain
exists for.
_Avoid_: missing model, dead model, unavailable

**Barred Model**:
A model a caller named that a Role or the model's own properties refuse:
the Cost Basis, a fair-use Allowance, an excluded Allowance, a missing
capability, too narrow a window. A named chain refuses whole on a Barred
Model. Nothing changed under the Dispatch; the caller asked for something
it may not have, and routing around a Role invariant would hide that.
_Avoid_: rejected model, forbidden model, filtered

**Cold Result**:
A Result returned fast with no tool calls. It means the Dispatch did not
do the work, whatever the text claims. Re-dispatch with an explicit
instruction to use its tools. A Cold Result is not a fault of the Route,
so it never advances the failover order.
_Avoid_: empty response, failure

### What a Dispatch leaves behind

**Run**:
The record of one Dispatch, held in one directory outside the repository.
It holds the Briefing, the Baseline, each Attempt, the Artifact and the
acceptance outcome. A Run is named by a sortable id and is never deleted
automatically.
_Avoid_: job, session, log

**Attempt**:
One launch of one Alias inside one Run. A Dispatch makes a second Attempt
only when the first failed and wrote nothing. Each Attempt resolves its
own Alias and its own environment, because a later Route can differ in
width from an earlier one.
_Avoid_: retry, try, invocation

**Driver**:
The process that runs the Attempt walk for one Run. A Dispatch that waits
is its own Driver. A detached Dispatch spawns one and returns. A Run is in
flight while its Driver lives, so a Run records the Driver's pid whichever
way it was started.

Two names predate this word and keep it: the `lane supervise` subcommand, and
the `supervisor.log` file a spawned Driver writes. Both are proper nouns for a
command and a file. Use "Driver" for the concept everywhere else.
_Avoid_: supervisor, parent, runner

**Progress Record**:
What a Run states about an Attempt still in flight: the turns so far, the
time of the last event, and the worker's pid. It is derived from the
Lane's own event stream and is disposable. It is never evidence, and a
reader ignores it once the Result exists. `lane` states these figures and
rules on none of them: whether a silent Lane is stalled or thinking is the
caller's judgement, as it is for a Reading.
_Avoid_: heartbeat, status, liveness, health

**Baseline**:
The git state recorded before a Lane starts: the HEAD commit and the
files already dirty. The Artifact is the difference from the Baseline, so
work the Dispatch did not do is excluded. Recording it is read-only; a
Dispatch never changes git state.
_Avoid_: snapshot, checkpoint, stash

**Single-Pass Role**:
A Role that reads a large input once and answers once, such as planner or
reviewer. Compaction cannot help such a Role, so a Single-Pass Role may
run with compaction disabled and reach a window above 200,000 without a
Wide Alias. That works only for a model id the harness does not
recognise. An Iterative Role must keep compaction, because it runs many
turns.

The two mistakes do not cost the same. A Role declared iterative when it
reads once forgoes one way to widen the window, and nothing else. A Role
declared single-pass when it runs many turns loses its context in the
middle of the work. So declare a Role single-pass only where the work
truly reads once.

Width is about work that needs the whole input at one time. A read that
splits into pieces is narrow work, whatever its size.
_Avoid_: one-shot, read-only, stateless

**Iterative Role**:
A Role that runs many turns: it reads, it acts, then it reads again. It is
the counterpart of a Single-Pass Role. Compaction must stay on, so an
Iterative Role cannot reach a window above 200,000 without a Wide Alias.

Iteration says nothing about the quality axis. An Iterative Role ranks on
any of the four, so reasoning work that runs many turns is an ordinary
Iterative Role and not a contradiction.
_Avoid_: multi-turn, conversational, stateful
