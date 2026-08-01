# An Allowance is the unit of scarcity

Status: accepted. The title read "and Guidance does not name it yet" until
2026-08-01. Guidance now names one on every Route — measured 78 of 78 — so the
fallback this ADR describes is a path for an older proxy rather than the
ordinary case. The decision is unchanged.

Cost Basis answers "may I spend?". It does not answer "which of my credentials
should this draw on?". This record adds the second question, names the key that
answers it, and states plainly what that key cannot do today.

## The gap, as an orchestrator found it

An orchestrating agent planned a 19-Dispatch build across five allowances and
reported five gaps. Two of them share one cause.

Every paid Route in that setup is a flat-rate subscription, so money is not the
scarce resource. The scarce resource is allowance headroom per credential. One
pool drained itself in a day.

Cost Basis cannot express that. A fair-use private host and a subscription seat
both report `flat_rate`, so a Role that accepts the basis accepts the host. A
bulk batch whose free Routes drain then walks into the capped host unthrottled,
and nothing refuses it.

The agent's own summary of the shape: `lane` answered "may I spend?" and nothing
answered "which of my five allowances should this draw on?".

## An Allowance is identified by the credential, never by the provider

Two subscriptions with one vendor are two Allowances. One running dry says
nothing about the other. So the key must name the credential a draw bills to.

`Route.allowance` holds that key. `Route.allowance_source` says where it came
from, and a reader must never act on the key without reading the source:

| Source | Meaning |
| --- | --- |
| `guidance` | Guidance stated an `allowance_id`. A true credential. |
| `profile` | A direct Profile, which is one credential by definition. |
| `provider_id` | The fallback. Names a provider, not a credential. |

## Amendment, 2026-07-28: Guidance publishes the key, and `group` was the wrong ask

The sibling delivered `allowance_id` the same day, and it did not derive it from
`group`. This record asked for the wrong source, and the correction matters more
than the request did.

`group` is a display heading. The sibling's own Policy code says it "names
nothing the code acts on", and a test pins that renaming it changes nothing.
Slugifying a sentence does not make it stable: renaming the sentence still moves
the key. That is precisely the staleness this record warned about, and the
request walked into it.

The credential names the allowance instead, which the sibling had already
implemented as `declared_pool_id` under its ADR 0009. It separates the two seats
with no new Policy input at all.

The published forms are `provider:<id>`, `pool:<name>`, `credential:<VARIABLE>`
and `alias:<alias>`. Use the whole string as a key and never parse inside it.

Measured 2026-07-28, after the change: `allowance_source` reads `guidance` on
every Route, and refusing the fair-use host costs 4 Routes of 70 rather than 20.
Both subscription seats survive that refusal. The harm this record documented is
gone.

`lane` needed no code change to gain this. It read `allowance_id` with `.get`
and fell back, so publishing the field was enough. That is the whole value of
requiring a field rather than reconstructing one.

## Warning: a new Guidance field does not raise `schema_version`

`allowance_id` and `fair_use` both arrived against major 3, unbumped. The
sibling raises the version when a field changes meaning or leaves, never when
one arrives, and it kept 3 deliberately here because `lane` pins the major and
fails loudly.

So every field this tool reads must be either required at the pinned major or
read with `.get`. A field added after a build is always the second kind. Adding
one to `_field` later is a decision to require it, and it belongs with a version
bump, never with a convenience edit.

## A fair-use Allowance is named, never failed over into

The second request asked for a `fair_use` Cost Basis. The sibling declined, and
was right: `cost_basis` states who bills, a fair-use host is genuinely
`flat_rate`, and a sixth value would have broken every consumer's five-value
map and changed ranking for no gain.

It shipped `fair_use` as a separate boolean instead. That splits the two
questions cleanly. Cost Basis stays truthful about the money; the flag carries
the risk, which is that the allowance is unmetered with no number stating the
line.

Selection therefore drops a fair-use Route unless the Dispatch has named that
Allowance, in `fair_use_allowances` or by pinning it with `--allowance`. The
guard holds in Model mode too, for the same reason the spend guard does: a
caller can know it wants this model and not know the host is fair-use.

## Warning: the fallback key collapses every declared Route into one bucket

This section describes an older proxy. It is kept because the fallback is still
in the code, and a build can meet a proxy that predates `allowance_id`.

Guidance states no allowance key. Measured 2026-07-28 on the operator's proxy:
all 20 declared Routes report `provider_id: "declared"`, and `entitlements`
aggregates the same 24 Offerings into a counts-only `.declared` block with no
per-provider state, no `reason` and no `earliest_refill_at`.

So the guard separates every ordinary provider and separates nothing inside
`declared`. It cannot tell two subscription seats apart. It cannot exclude a
fair-use host without also excluding the seats beside it.

Measured 2026-07-28: excluding that one bucket took an ordinary Role from 58
Routes to 42, and removed both seats along with the host.

The key exists upstream and is not published. The operator's Policy already
declares a `group` per declared Alias, one line per credential. Guidance does
not emit it. So the request is small, and it is written up under `.scratch/`.

ADR 0001 forbids this project from reconstructing the key by parsing an Alias
string, and that rule holds here. The suffix and the naming convention are the
sibling's settings, and a guess would break the day they changed. `lane` reads
`allowance_id` when Guidance states one, falls back to `provider_id`, and
reports which it used. When the field lands, nothing here changes.

## Warning: a cap counts this tool's Dispatches only

The ledger records one draw per Attempt: the Allowance and the time. A Role may
cap an Allowance three ways: refuse it outright, hold it to N concurrent Lanes,
or hold it to N Attempts inside a window.

Nothing in that count sees a Subagent, a plain `claude` session, another
checkout of this tool, or any other client. They all draw on the same
credential. So a count is a floor on the real draw, never the provider's
ceiling, and a cap that is not reached does not prove headroom.

Every message and every JSON field built from such a count says so. A number
that looks authoritative and is not is worse than no number: it invites a plan
to be paced against it.

## `lane` enforces a cap; it does not schedule across Allowances

The same report asked for round-robin across two seats. That is refused, and
ADR 0006 records why in its own words.

`--allowance` pins one Allowance and Selection keeps every Route inside it, so
failover still walks. The caller decides which credential to drain; `lane`
enforces the decision and reports what it drew.

Nothing here re-sorts a Candidate list.

## Consequences

A Role gains `exclude_allowances`, `allowance_caps` and
`requires_capabilities`. Each has a per-Dispatch override, because spend and
pacing are properties of the moment rather than of the task. The default is
empty in every case: a guard is opt-in and never inherited.

Selection filters in this order: Cost Basis, pinned Allowance, excluded
Allowances, per-Allowance caps, required capabilities, width, minimum context.
Money stays first, so an allowance refusal never offers a Route the Role could
not have spent on anyway.

Three new `no_route` filters exist: `allowance`, `allowance_excluded` and
`allowance_cap`. A refusal on a key from `provider_id` states that the key is
coarse.

Every Attempt reports its Allowance and where the key came from, so burn is
attributable to a credential rather than only to a dollar total.

`lane dispatch --dry-run` resolves the Route and reports what it would draw,
including a rollup per Allowance. It reports no headroom, because nothing this
tool reads knows any. `litellm-maintainer entitlements --json` owns that, and
`lane` still does not call it.

Guidance published the key on 2026-07-28, so `allowance_source` reads `guidance`
against a current proxy and the coarse-key warning no longer fires. The fallback
stays for an older one. Delete it when no proxy in use predates the field, and
delete the warning with it: a warning that cannot fire still costs a reader.

## Amendment, 2026-07-29: `lane` now reports a Reading

The sentence above, "it reports no headroom, because nothing this tool reads
knows any," is superseded. The sibling now publishes a Reading per Route, and
`lane` reads it and reports it. See ADR 0009 for the record: `lane` reports
the Reading and decides nothing with it, so the enforcement argument in this
record is unchanged.
