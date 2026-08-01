# A Reading reports, and never decides

`lane` now reads a Reading: how drawn an Allowance is, as a source the operator
mapped by hand measured it. Guidance states it per Route. `lane` copies the
figure into its own output and reports it. It sorts nothing by a Reading,
demotes nothing on one, and refuses no Dispatch on one.

## The gap this closes

Read live, coding axis, 2026-07-29: 79 Routes across 11 Allowances. 40 Routes
carry a Reading. 16 carry a scale label.

Before this record, `lane` stated a Reading did not exist. A dry run said
"nothing `lane` reads knows any", and that sentence was false the day the
sibling project started to publish the figure per Route, for every Allowance
the operator maps. An orchestrating
agent that believed the sentence never made the join, and one that made it
anyway had to call a second tool by hand for a number already sitting on the
document in front of it.

`lane` now reports the figure it already receives. That is the whole change.

## The refusal: ordering Selection by a Reading

The sibling proposed ordering Selection by headroom, so a fan-out would spread
its draw across credentials on its own. `lane` refuses.

Spreading a draw is planning. It needs to know which tasks are queued, which
of them matter most, and which Allowance refills soonest. `lane` sees one
Dispatch and none of that. Reordering Candidates to spread load would make
this tool a scheduler, competing with the orchestrator that already holds the
plan. The Candidate order stays the order Guidance stated, which is the
failover order, whatever the Readings say.

## Two further reasons to read the Route figure and nothing else

The Route figure is the binding window. A Route of the shape
`claude-<provider>-<model>`, scoped inside a Sub-allowance, reads 90.0%, the
same figure its parent pool reports, and not the 61.0% of its own scoped
Sub-allowance window. That is correct: binding is the worse of the two
figures, and the Route's own figure already carries it. The Allowance-level
read is not blind to the Sub-allowance: every window in an `entitlements`
headroom names its `sub_allowance_id` and its `admitted_members`. What it does
not state is the figure per Route. A caller who starts there must join windows
to Routes to learn which Route the tighter cap binds. The Route figure carries
the binding figure with no join.

An Allowance rollup read from the sibling's `entitlements` command can be
pessimistic in the other direction. A window can read full while every
Offering it governs is Withheld. The figure then describes capacity that no
longer exists, not capacity that is spent. Measured 2026-07-29: one Allowance
read 100.0% while it admitted nothing, with all 11 of its Offerings Withheld.
`lane` rolls up only surviving Candidates —
Routes that Selection admitted and that are callable — so it cannot inherit
that trap. Every member of `lane`'s rollup already cleared Selection.

## Absence means unmeasured, and the sibling said so first

The sibling was asked to suppress a Reading on an Allowance that admits
nothing, so a reader could not mistake a full figure for live capacity now
spent. It refused: absence means
unmeasured, and giving absence a second meaning to spare a reader one join
breaks the first meaning for every other reader of the same field.

`lane` adopts that rule. It renders an absent Reading as unknown. It never
renders one as zero, and it never omits the key to mean "no problem here". The
measurement bears this out: one Allowance held six Routes to one provider, and
two of them reported no Reading at all, because the free plan slots one quota
per model and those two Routes held no slot. Rendering that absence as 0%
would read as free capacity. It is the opposite: nobody has measured it.

## What nobody can verify

A mapping from an Allowance to a source that measures it is written by hand.
The sibling's `doctor` command catches a mapping that rotted after the fact —
a source key that matches no Reading, a slot the source stopped publishing, a
member that names no known Health Key. It cannot catch a
mapping that was wrong on the day the operator wrote it, because a wrong
figure reads exactly like a right one. Nothing on either side of the join can
tell the two apart.

So a Reading is good enough to order a fan-out by. That ordering is the
orchestrator's job, and a wrong figure there costs a suboptimal plan. A
Reading is not good enough to refuse a Dispatch on. A wrong figure used to
refuse costs the work itself, on the strength of a number nobody can check.
That is the line this record draws, and it is why `lane` reads a Reading only
to report it.

## The sibling holds the same line

The sibling's own `headroom.demote_at_full` setting defaults off, on the same
proxy that publishes the Readings measured above. A full Reading changes no
ranking there either. `lane`'s refusal to decide on a Reading is not a
narrower policy than the sibling's; it is the same policy, read from the other
side of the join.

## Consequences

Every place `lane` describes a Route now carries the Reading and its scale
label: the resolved Route of a dry run, each Route in the failover order, each
Candidate a refusal drops, and each Attempt recorded in a Run. A dry run also
gains a per-Allowance summary: the distinct shares its Routes reported, how
many reported none, and the age of the oldest reading among them. It states no
single figure per Allowance, because a Sub-allowance can bind tighter than its
parent and no one figure would be true of both.

`lane` grows no threshold and no per-Dispatch warning built on a Reading. That
is policy, and policy belongs to the orchestrator. See ADR 0006 and ADR 0008
for the wider argument that `lane` enforces a declared constraint and never
schedules across Allowances on its own.

## Amendment, 2026-07-29: a demotion is not a refusal, so it drops no Route

This record was contradicted by the code on the day it was written. The sibling
answered our reply the same day, and the answer named the contradiction.

Selection dropped every Route whose `recommendable` was false. That is right for
a measured refusal. Keeping such a Route would burn an Attempt on a refusal the
sibling already made and reported.

A demotion is not a measured refusal. The sibling documented
`not_recommended_because` in full, and it separates the two. `"exhausted"` is a
measurement: the sibling called the Offering and was told no. `"headroom"` is a
report, and the sibling states so itself: it travels through a hand-written
mapping and a source that documents no contract, and either can rot. A demoted
Route stays reachable by its exact Alias.

So dropping a Route on `"headroom"` refuses a Dispatch on the strength of a
Reading. This record forbids exactly that. Verified 2026-07-29 with a crafted
Guidance document: a Route carrying `"headroom"` was dropped the same way as a
measured exhaustion.

Selection now keeps a Route whose only reason is `"headroom"`, and reports the
demotion, so a kept Route never reads as an ordinary one. Every other reason
still drops, and that includes a reason this build does not know. A reason with
no name is not evidence of a report, and a value the sibling adds later must not
become kept capacity by silence.

Nothing fires today. `demote_at_full` defaults off, and it is off on this
machine. The fix is for the day somebody turns it on, when the failure would
otherwise be silent: work would stop on a figure nobody can check, through a
path nobody designed.

One part stays unverified. `callable_now` is a row-level field, and whether the
sibling sets it false when every Route in a row is demoted is unknown here,
because the setting is off. So `callable_now` and `available` are untouched, and
a row reporting `callable_now: false` still drops. Ask the sibling rather than
guess, and do not write a guard against an answer nobody has.

## Second amendment, 2026-07-29: the row gate had the same defect

The sibling answered the open question the same day, and the answer was yes.

`callable_now` is true where a row holds one recommendable Route. A demoted
Route is not recommendable. So a row whose every Route is demoted reports
`callable_now: false`, and it reports the same value an all-exhausted row
reports.

The first amendment therefore fixed half the defect. The per-Route rule kept a
demoted Route, and the row gate then dropped every Route in a fully demoted row
before that rule was reached. Work still stopped on the strength of a Reading,
one level up.

Asking was still right. A guard written on a guess would have keyed on
`callable_now` alone, which cannot separate a demoted row from an exhausted one.
Both read false, and the field carries no cause.

The sibling shipped the cause. A row now states `not_callable_because`, with the
same value set a Route uses. `"headroom"` means every Route in that row is
demoted only by a Reading, and each stays `available` and not `exhausted`.

So Selection reads the row's reason rather than the row's flag. A row exempted
for `"headroom"` keeps its Routes, and every other reason drops them, `null` and
unknown values included. The two rules compose: an exempted row still tests each
Route, so a mixed row keeps what is merely demoted and drops what was measured.

Two lessons, and the second is the general one.

A flag says a thing happened. A cause says why, and only a cause separates a
measurement from a report. Where this project must treat the two differently, it
needs the cause, and a flag alone is not enough however convenient it reads.

And a fix verified at one level can leave the same defect at another. The
per-Route rule was tested and correct. Nothing tested the row above it, because
the row gate predated the distinction and looked settled.

### One case still refuses on a Reading, and it is deliberate for now

**Fixed by the third amendment below, 2026-07-30. This section is the record of
the decision, not the current behaviour. Nothing refuses on a Reading now.**

A row that is not callable states its measured cause, because a fact outranks a
report. Such a row can hold one Route that no measurement touched: `available`
is true, `exhausted` is false, and its own reason reads `"headroom"`. The row
gate drops that Route with the rest of the row.

So this record is not yet honoured in full. That one Route is refused on the
strength of a Reading.

The shape is reachable in principle. `callable_now` is false whenever no Route
in a row is recommendable, and a Route is not recommendable when it is exhausted
OR when it is demoted. A row holding one exhausted Route and one demoted Route
therefore reports `callable_now: false` with a measured row reason.

It is not fixed yet for two reasons. Nobody has confirmed that the sibling emits
that shape, and the question is asked. And the obvious fix is larger than it
looks: if `callable_now` is false exactly when no Route is recommendable, then
every Route in such a row carries its own reason, and the per-Route rule alone
already decides each one. The row gate would become redundant. Deleting a gate
because a derived field is believed to imply another is the coupling ADR 0001
warns against, and it should not be done on an inference.

Nothing emits the shape today, because `demote_at_full` defaults off.
`tests/test_guidance.py` pins the current behaviour under a name that says it is
a limitation, so a later change to it is deliberate rather than accidental.

## Third amendment, 2026-07-30: the row's reason decides nothing

The sibling answered both open questions, and the limitation above is now fixed.

A callable row states `null` whatever it holds, so a demoted Route inside one
was never at risk. That reading was right.

The other shape occurs, and it is not contrived. The sibling named it: an
exhausted passthrough Route beside a demoted one, joined by a Reference Model.
That is the shape the operator's own seats and subscription already have. The
sibling also stated what it intends: read each Route's own reason and ignore the
row's.

What unblocked the fix was neither of those. It was the biconditional becoming a
guarantee. `callable_now` is false exactly when every Route in the row carries a
non-null `not_recommended_because`, and that is now written into the sibling's
schema reference rather than derived by a reader from two other properties.

The previous amendment refused to delete the row gate on an inference. That
refusal was right and it is worth keeping the reason. Two properties that happen
to imply a third are not a contract, because either can move without the
implication being revisited. A stated guarantee can be relied on, and a derived
one can only be re-derived.

So Selection now reads a Route's own reason and nothing above it. A Route drops
when it is unavailable, or when it is not recommendable for a reason other than
`"headroom"`. The row's reason is reported and never acted on. A test states the
rule directly: one Route, four different row reasons, one outcome.

One guard survives the deletion. A Route that is not callable while stating no
reason contradicts the guarantee. It is dropped, because a reason with no name is
not evidence that nothing was measured, and a broken guarantee must cost
conservatism rather than spent capacity. The guarantee makes that branch
unreachable, so it is a guard and not a rule, and the test that covers it says
so.

Live behaviour did not change. Measured 2026-07-30: the only uncallable row on
the proxy held Routes whose own reason read `"health"`. The old rule dropped them
through the row and the new rule drops them through each Route.
