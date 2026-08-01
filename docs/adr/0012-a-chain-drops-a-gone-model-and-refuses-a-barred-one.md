# A chain drops a Gone Model and refuses a Barred one

Status: accepted. Revises ADR 0007, which made one named model that fails a
guard refuse the whole Dispatch.

ADR 0007 refused the whole chain to stop a silent loss. A caller that names
three models and receives two reads a walk over two Routes as a walk over
three. That reasoning is about silence, and it holds.

The refusal is the wrong remedy. It also fires when the world changed under
the Dispatch, and that is the event a chain exists for.

A chain now splits by cause. A **Gone Model** is dropped, named in
`chain_dropped`, and the walk continues on the rest. A **Barred Model** refuses
the whole Dispatch, as before. Nothing is ever dropped in silence.

## Considered options

One simpler option was rejected: drop every unbuildable member and report it.
That routes around a Role invariant. A Dispatch names a model the Role may not
spend on, or one too narrow for the work, and it then runs somewhere else. A
caller must learn that its own instruction was refused. Re-dispatch with a
corrected chain costs nothing.

## The split

Gone, so dropped: `model_not_offered`. Guidance offers no callable Route for
the model. It withdrew, or the proxy stopped serving the Alias.

Barred, so fatal: `cost_basis`, `fair_use`, `allowance_excluded`,
`capabilities`, `needs_width`, `min_context`, `model_not_declared`,
`model_repeated`, `model_not_named`. Each is deterministic. A Role forbids the
model, the model lacks a property, or the caller wrote the flag wrongly.

## Consequences

Refusing the whole chain and refusing one member now read differently, so a
`no_route` on a chain means every member was Gone or one was Barred, and the
document says which.

Measured 2026-07-31, run `20260731T200442686128-ja8po2`: a two-model chain
resolved `no_route` with `filter: model_not_offered` on the first member. The
fallback was never built, and 79 Routes were on offer at the time.
