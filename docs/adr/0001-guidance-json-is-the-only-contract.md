# Guidance JSON is the only contract with the proxy project

This project reads `litellm-maintainer guidance --json` and nothing else
from its sibling. It does not read that project's Policy, its Feed
Document, its Health State or the generated `config.yaml`. It does not
import its Python. It does not know a provider id.

## Why a seam here

The two projects answer different questions, and only one of them is
Claude-specific.

`litellm-model-config-maintainer` answers "what does this proxy serve, at
what cost, with what window". Those are facts about Offerings. They hold
whatever harness calls them.

This project answers "which Role gets which model, and how is the work
handed out". That is Claude Code's shape: a Subagent capped at 200,000
tokens, a context budget read from the model name, a profile mechanism for
running a second session. A harness that honours the proxy's `model_info`
needs none of it.

Mixing them would push Claude-specific reasoning into a tool the next user
runs against a different harness.

## What the seam costs

A wide window is unreachable unless Guidance names the Wide Alias. It
reports the window on the plain Alias, which does not deliver it. Closing
that is the sibling project's job, because only it knows which Aliases it
generated and why. This project must not reconstruct that by appending a
suffix it guessed: the suffix is the operator's setting there, and a guess
would break the moment they changed it.

So this project may require a Guidance field, and must not work around its
absence by string manipulation.

## Amendment, 2026-07-28: a provider id is read, and it is not a credential

This record once said the project does not know a provider id. It does now.
Guidance states `provider_id` per Route, and Selection reads it as the fallback
key for an Allowance.

That is a fallback and not the answer. A provider id names a provider; the unit
of scarcity is the credential a draw bills to. Measured 2026-07-28: all 20
declared Routes on the operator's proxy report `provider_id: "declared"`, so the
key collapses several credentials into one bucket.

The rule above is what stops that being papered over. The Aliases inside the
bucket do encode the credential, and parsing them is exactly the string
manipulation this record forbids. So `lane` reads `allowance_id` when Guidance
states one, falls back to `provider_id`, and reports which it used. The field is
requested, not invented. See ADR 0008.

## Consequences

We depend on a version, not on a file layout. Guidance carries
`schema_version`; parse against that.

A change to Selection, naming, Aliases or the Feed reaches us only through
Guidance. If it does not appear there, it does not exist for us.

We never state a model name, a price or a context window in this
repository. Every one of them comes from a Guidance answer at dispatch
time. A hardcoded model here would be the exact artifact both projects
exist to remove.
