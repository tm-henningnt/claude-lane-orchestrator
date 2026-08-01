# Two ways to choose a model: a Role, or the caller

A Dispatch chooses its model one of two ways.

**Role mode.** The caller states a Role. `lane` asks Guidance for that Role's
axis and picks the first Route that passes every filter. The caller names no
model. This is the original mode and it stays the default.

**Model mode.** The caller names the model. `lane` performs no scoring and no
ranking. It checks that the model is reachable and that the Role permits its
Cost Basis, then dispatches.

This record supersedes an earlier recommendation against letting a caller name a
model. That recommendation was made before the direct Profile existed, and it
was wrong for two reasons stated below.

## Why the caller must be able to name a model

Guidance cannot score a model it has never heard of. A direct Profile talks to
one provider without the proxy, so none of its models appear in any Guidance
answer. Role mode is not merely unhelpful there; it is impossible. Without Model
mode a direct Profile cannot be dispatched at all.

The caller also sometimes knows more than an axis score. An axis is one number
over a whole model. A task can need a specific strength that no axis captures,
and the orchestrating agent may hold capability information this tool does not.

The objection to naming a model was staleness: a named model goes stale when a
provider changes. That objection only holds when the staleness is silent. Here
it is loud. A named model that is withdrawn produces a `no_route` naming the
model, so the caller learns its assumption broke and can replan.

## Amendment, 2026-07-28: `--model` takes an ordered chain

Model mode dispatched once, and that cost the caller a real trade. Naming a
model was the only way to control which Allowance drained, so a caller had to
choose between controlling the draw and surviving a refusal.

`--model a,b,c` removes the trade. `lane` builds one Candidate per named model,
keeps the caller's order, and hands the list to the same failover walk Role mode
uses. The order the caller wrote is the failover order. Nothing is scored, and
nothing is re-sorted.

Every guard still applies per named model. One member that fails a guard refuses
the whole Dispatch, naming the model and the guard. A caller that named three
models and silently received two has lost the fact it most needed, and would
read a walk over two Routes as a walk over three.

**Superseded in part by ADR 0012, 2026-08-01.** That rule was written against
silence, and refusing was the wrong remedy for half the cases it caught. A
member Guidance no longer offers is now dropped, named in `chain_dropped`, and
the walk continues: a withdrawn model is the event a chain exists for. A member
a Role forbids still refuses the whole Dispatch, exactly as this paragraph
says. Read ADR 0012 for the split.

A model named twice is refused too. A repeat is not a second Route, so the walk
would spend an Attempt retrying one refusal.

## Warning: `lane profiles` and Guidance can report different Cost Bases for one model name

This is not a disagreement to reconcile. Both answers are right, and they
describe two different Routes to one model.

Measured 2026-07-28. `lane profiles` reported `flat_rate` for a model on a direct
Profile, because that Profile is a subscription seat and the operator declared
it. Guidance reported `passthrough` for the proxy Alias of the same name,
because that Route bills the calling client's own credential.

The names coincide for the reason this record already warns about: the proxy
mints passthrough Aliases whose strings match the real model ids. So the same
string reaches two endpoints with two billing paths.

`lane profiles` now reports `cost_basis_source: "operator"` on every declared
model, so the two figures can never be read as one field contradicting itself.
Compare a basis only against another from the same source. A direct Profile also
reports its `allowance`, because one credential serves it. See ADR 0008.

## Warning: naming a model bypasses scoring, never the spend guard

ADR 0006 makes a Role's Cost Bases a filter rather than a preference. Model mode
does not weaken that.

For a proxy alias, `lane` finds the Route in Guidance and reads its
`cost_basis`. For a direct model, it reads the `cost_basis` the operator
declared in the Profile. Either way, a model whose Cost Basis the Role does not
accept is refused, and the refusal says so.

So a caller can pin a model. A caller cannot pin its way onto the direct-bill
tier by accident.

## Two kinds of Profile

A Profile declares its kind, because the two kinds resolve a model differently.

`proxy` — every model comes from Guidance. Role mode and Model mode both work,
and a named model is validated against Guidance.

`direct` — the Profile talks to one provider. Guidance is never consulted.
The operator declares each model in the Profile: its id, its context window and
its Cost Basis. Only Model mode works, because there is nothing to score.

A direct Profile's models are static configuration, and static configuration
goes stale. That is accepted here, and it is the operator's to maintain: no
tool can read a window out of a provider that does not publish one. ADR 0001
still forbids this repository from naming a model; it does not forbid the
operator's own configuration from doing so.

## Warning: `kind` follows the model source, not the model name

A Profile's kind says where the model list comes from. It does not say which
endpoint the Profile talks to, and the two can look the same when a name
coincides.

A Profile reaching Anthropic directly is `direct`, not `proxy`. Guidance
describes what the proxy serves, so it cannot answer for a Profile that does not
use the proxy.

The trap is that calling it `proxy` appears to work. The proxy's passthrough
Aliases for Claude models are the same strings as the real model ids, so a named
model resolves and the Dispatch succeeds. It would break the day the proxy
renamed or withdrew that Alias, for a Lane that never used the proxy.

Ask which question the kind answers: "who lists the models?" A Profile whose
models an operator declares is `direct`, whatever endpoint it reaches and however
familiar the ids look.

## Where the window comes from

`lane` sets the width variables per Dispatch, never in a Profile. It reads the
window from the first source that answers:

1. `--max-context N`, when the caller states it. The caller may know a window
   the tool cannot read.
2. The Route's `context_tokens` from Guidance, for a proxy alias.
3. The model's declared `context_tokens`, for a direct model.
4. Otherwise 200,000, the harness default.

The rules from ADR 0005 are unchanged. A Wide Alias is preferred where one
exists. `DISABLE_COMPACT` and `CLAUDE_CODE_MAX_CONTEXT_TOKENS` move together or
not at all. Only a Single-Pass Role may lose compaction. The pair does nothing
on a model the harness already recognises.

## Warning: never set a width variable in a Profile's `.env`

Found 2026-07-27 in the operator's own setup. A direct Profile set
`CLAUDE_CODE_MAX_CONTEXT_TOKENS=983616` and did not set `DISABLE_COMPACT`. The
override alone is inert, so every session under that Profile had budgeted
200,000 tokens rather than the 983,616 the operator intended, and nothing
reported the loss. The seed design notes had recorded the variable as "safe" on
that Profile. Safe, and inert.

That is the argument for setting the pair per Dispatch. A program writes both or
neither. A hand-edited `.env` writes whatever was typed, and a silent no-op
looks exactly like success.

`lane` reports `context_window_seen` for every Attempt, so an inert lever now
shows up on the first Dispatch instead of never.

## The Role still matters in Model mode

A Role states properties of the work, not of the model. Those still apply when
the caller names a model:

- `cost_bases` — the spend guard, as above.
- `single_pass` — whether compaction may be disabled to reach a wider window.
- `needs_width` and `min_context` — a named model that cannot hold the number is
  refused, so a width requirement is never satisfied on paper.

Only the axis is unused in Model mode, because nothing is being scored. For a
direct Profile the axis is unused always.

## Consequences

`--model <id>` selects Model mode. `--max-context <n>` states a window. Both are
per-Dispatch; neither belongs in a Role, because a Role must not name a model.

A `no_route` in Model mode names the model the caller asked for and why it was
refused: withdrawn, or a Cost Basis the Role rejects, or too narrow for the
Role's width requirement.

`lane profiles` lists what is configured, so an orchestrating agent discovers
the Lanes this machine has rather than assuming another machine's. A direct
Profile lists its models; a proxy Profile does not, because Guidance answers
that question live.

An operator who adds a provider adds a Profile and its models. Nothing in this
repository changes, and no model name enters it.
