# claude-lane-orchestrator

Picks a model per Role and dispatches the work, inside the Claude Code harness.

## What this is for

You pay for inference from several providers. Claude Code can reach almost none
of it.

A Subagent, the obvious way to hand work out, budgets 200,000 tokens whatever
model it runs, and its `model` parameter takes four tier names rather than a
model id. So you cannot send it to a cheap provider to save money, and you cannot
send it a large input. Meanwhile a flat-rate window you already paid for goes
unused, and work that could have run for nothing runs on your most expensive
capacity.

This tool dispatches that work instead. You state what the work is *for*; it
asks which model fits, launches a separate Claude Code process to do it, and
hands back evidence rather than a claim.

## Where this sits

Three projects, each answering one question. Only this one knows anything about
Claude Code.

```
model-discovery-feed              what models exist, across providers
        │  a provider-agnostic feed
        ▼
litellm-model-config-maintainer   what this proxy serves, at what cost,
        │                         and whether it answers right now
        │  guidance --json  ·  entitlements --json
        ▼
claude-lane-orchestrator          which model gets this work, and did it
                                  actually do it
```

[**model-discovery-feed**](https://github.com/tm-henningnt/model-discovery-feed)
publishes a provider-agnostic model discovery feed: which models exist, their
windows, their scores. It is not a proxy and not a router.

[**litellm-model-config-maintainer**](https://github.com/tm-henningnt/litellm-model-config-maintainer)
reads that feed, applies your policy, checks the models actually answer, and
writes the proxy's `config.yaml`. It then answers two questions for any client:
`guidance` says which model to use for a kind of work, what it costs and how wide
its window is; `entitlements` says what is withheld and when it refills.

**This project** reads `guidance` and dispatches. It owns the Lane: how one is
launched, how it is briefed, how its result is judged, and which Role gets which
model. It never reaches into the other projects' Policy, Feed or config. That one
JSON answer is the whole contract — see
`docs/adr/0001-guidance-json-is-the-only-contract.md`.

The split matters because only the last step is Claude-specific. The first two
answer facts about models that hold for any client. This one exists because
Claude Code reads its context budget from the model *name*, and because a
Subagent cannot be pointed at an arbitrary model.

The two upstream projects power the proxy Lanes only. A direct Lane reaches its
provider without them — see the requirements below.

## The two ways to hand work out

- A **Subagent** runs in the same process. Its context budget is fixed at
  200,000 tokens, whatever model it runs. Measured — see
  `docs/adr/0002-a-subagent-cannot-be-widened.md`.
- A **Lane** is a separate Claude Code process with its own environment, so it
  carries its own model, its own credential and its own context budget.

A Lane is the only way to reach two things. A window wider than 200,000 tokens.
And a model you choose by name: with a Subagent you choose a tier, and the
Profile chose the model — see
`docs/adr/0004-a-subagent-cannot-run-a-proxy-alias.md`.

## Three kinds of Lane

Run `lane profiles` to see what this machine has. Another machine has different
Lanes, so discover them rather than assume them.

**A proxy Lane where a Role picks the model.** Pass `--role` and no model.
`lane` asks Guidance for that Role's axis and walks the callable Routes. Failover
is automatic.

**A proxy Lane where you name the model.** Add `--model <alias>`, or
`--model a,b,c` for a chain in your own failover order. Nothing is scored,
because you chose. `lane` checks Guidance still offers each Alias, then walks
the chain. A member Guidance no longer offers is dropped, named in
`chain_dropped`, and the walk goes on without it. A member the Role forbids
refuses the whole Dispatch, because routing around a Role invariant would hide
that your own instruction was refused. See
`docs/adr/0012-a-chain-drops-a-gone-model-and-refuses-a-barred-one.md`.

**A direct Lane.** A Profile whose `kind` is `direct` reaches one provider
without the proxy. Guidance has never heard of its models, so `--model` is
required and each model must be declared in `profiles.toml` with its window and
its Cost Basis.

Naming a model bypasses scoring. It never bypasses the spend guard below. See
`docs/adr/0007-two-ways-to-choose-a-model.md`.

## What it is not

**It is not a model catalogue.** It states no model name, no price and no
context window. It asks
[litellm-model-config-maintainer](https://github.com/tm-henningnt/litellm-model-config-maintainer)
instead:

```
litellm-maintainer guidance --for <axis> --json
```

That answer is the whole contract between the two projects. This one reads
JSON and dispatches; it never reaches into the other's Policy, Feed or
config. See `docs/adr/0001-guidance-json-is-the-only-contract.md`.

**It is not a proxy.** The proxy, the Aliases and the model metadata are
that project's job.

**It is not harness-agnostic.** Everything here exists because Claude Code
derives its context budget from the model name rather than from what the
proxy reports. A harness that honours the proxy's `model_info` needs none
of it.

## Warning: never commit a credential

A Lane profile carries an auth token and a base URL. Those live in the
profile directory, never here. `.scratch/` is gitignored because issue
text names private hosts and subscription state.

A Run directory holds every Attempt's output. That output can echo file
contents and host names. The Run directory lives outside the repository,
at `${XDG_STATE_HOME:-~/.local/state}/claude-lanes/runs/`, so no
`.gitignore` entry can be forgotten.

## Requirements

For every setup:

- **Python 3.13 or later.** `lane` uses the standard library only at run time.
- **Claude Code.** A Lane is a `claude -p` process, so the `claude` CLI must be
  installed.
- **`git`**, for the Baseline and the Artifact.
- **[`aimux`](https://github.com/Digital-Threads/aimux)**, to build and inspect
  the Profiles a Lane runs under. See the setup below.

For proxy Lanes only:

- **[`litellm-maintainer`](https://github.com/tm-henningnt/litellm-model-config-maintainer)**,
  on `PATH`. `lane` reads `guidance --json` from it for every Attempt on a proxy
  Profile. Without it, a proxy Lane cannot resolve a model.
- **A running LiteLLM proxy**, which that tool configures. Upstream of both sits
  [model-discovery-feed](https://github.com/tm-henningnt/model-discovery-feed).

A setup with only direct Lanes needs none of the proxy stack. A direct Dispatch
never calls `litellm-maintainer`: you declare each model in `profiles.toml`, and
every Dispatch names one with `--model`. What you give up is Role mode, because
nothing can score a model Guidance has never seen.

`lane` does not call `aimux` at run time. It reads a Profile's `.env` and points
`CLAUDE_CONFIG_DIR` at the Profile's directory itself, so nothing is delegated
once a Profile exists. A Profile built by any other means works, as long as the
path holds an authenticated Claude Code configuration directory.

What `aimux` gives you is the part that is genuinely awkward: the symlink farm
over one shared source, the `private` list that keeps each Profile's credential
and `.env` its own, and provider presets that fill in a base URL. Doing that by
hand is possible and tedious.

## Guided setup: paste this into Claude

The sections below describe every setup step. You can also let Claude do the
walking. Paste this prompt into a Claude Code session — it assesses what this
machine already has and does only the missing steps, so it works from scratch
and from any half-finished state.

````
Set up claude-lane-orchestrator (`lane`) on this machine. I may already have
some of it. Assess first, report what you find, then close only the gaps.
Ask me one question at a time, and confirm before every step that changes
state.

## 1. Assess

Check each item and show me the results before you change anything:

- Is `lane` on PATH? Run `lane --help`.
- Is the repository cloned? If you cannot find it, offer to clone
  https://github.com/tm-henningnt/claude-lane-orchestrator.git
- Is the `claude` CLI installed?
- Is `aimux` installed? Run `aimux --version`. It builds the authenticated
  Profiles a Lane runs under: https://github.com/Digital-Threads/aimux
- Do `~/.config/claude-lanes/profiles.toml` and `roles.toml` exist? When
  `lane` runs, check both with `lane profiles` and `lane roles`.
- Is the proxy stack present? Run
  `litellm-maintainer guidance --for coding --json`. Proxy Lanes need it;
  a direct-only setup does not.
- Is the skill installed? Check `~/.claude/skills/lane-dispatch/SKILL.md`.

## 2. Ask which Lanes I want

- A proxy Lane reaches every model a local LiteLLM proxy serves, and a Role
  can pick the model. It needs the proxy and `litellm-maintainer`.
- A direct Lane reaches one provider without the proxy and needs neither,
  but I must declare each model by hand and name it per Dispatch with
  `--model`.

## 3. Close the gaps, in this order

1. Install `lane`: in the repository, `python3 -m venv .venv`, then
   `.venv/bin/pip install -e .`, then link `.venv/bin/lane` onto my PATH.
2. Create one dedicated Profile per Lane:
   `aimux profile add lane-<provider> --provider <preset>`. Never reuse a
   Profile I use interactively. Name each Profile after its provider.
3. Hand authentication to me: `aimux auth login <profile>` is interactive,
   so I must run it. Verify afterwards with `aimux status`.
4. Write `~/.config/claude-lanes/profiles.toml` and `roles.toml`, starting
   from `examples/` in the repository. For a direct Profile, ask me for
   each model id, its window and its Cost Basis before you declare it.
5. Install the skill: `ln -s <repository>/skill ~/.claude/skills/lane-dispatch`
6. Verify: `lane profiles` and `lane roles` both answer, and every Profile
   I asked for appears with the right `kind`.

## Rules you must not break

- Never write `CLAUDE_CODE_MAX_CONTEXT_TOKENS` or `DISABLE_COMPACT` into a
  Profile's `.env`. `lane` sets that pair per Dispatch; the override alone
  is inert and hides its own failure.
- In a direct Profile, declare the window the *id* yields, not what the
  model can do: an id ending in `[1m]` gets the wide number, the plain id
  gets 200000.
- Leave `cost_bases` at its default (free and flat_rate) unless I say
  otherwise. Real money must be named, never inherited.
- Read the repository's README.md and examples/*.toml before you write any
  configuration.

When everything checks out, offer one optional smoke test: a small
read-only dispatch with `--wait` on the cheapest Lane. Read its `status`
field, never its exit code.
````

## Install

`lane` needs Python 3.13 or later. It uses the standard library only at
run time.

```
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

The editable install adds a `lane` console script to the virtual
environment's `bin/` directory. Link it onto your PATH, for example:

```
ln -s "$(pwd)/.venv/bin/lane" ~/.local/bin/lane
```

## Install the skill

The repository ships an agent skill at `skill/SKILL.md`. It carries the
judgement `lane` cannot make for an orchestrating agent: Lane or Subagent, how
to write a Briefing, and how to read a Result. Link the directory into Claude
Code's skill folder:

```
ln -s "$(pwd)/skill" ~/.claude/skills/lane-dispatch
```

The link keeps the deployed skill identical to the repository's copy, so a
`git pull` updates both.

## Warning: read this before you authenticate a Profile

A Profile must be authenticated before a Lane can use it. Authentication
is not portable. Measured 2026-07-27: a copied configuration directory
reports `Not logged in`, even with the same `.env` file. So create a
Profile once, by hand, and never at dispatch time.

## One-time Profile setup

`lane` needs one authenticated Profile before its first Dispatch.

Give `lane` its own Profiles. Do not point it at a Profile you use
interactively: `lane` decides compaction and the window per Dispatch, and it
cannot do that if the Profile's `.env` has already decided.

Name a Profile after its provider, not after the mechanism. `lane-anthropic` and
`lane-<provider>` stay readable when a third provider arrives; `lane-direct` does
not, because the next direct Profile needs the same name. The name lands in every
Run record, so it should say which provider answered.

1. For a provider `aimux` has a preset, run
   `aimux profile add lane-<provider> --provider <preset>`. It prompts for the
   token only, and it writes a clean `.env`. Prefer this to cloning: a clone
   inherits whatever the source Profile set, including width variables.
2. For the proxy, `aimux profile clone <your proxy profile> lane-proxy` is safe
   when the source sets no width variable. Check with
   `grep -c CLAUDE_CODE_MAX_CONTEXT_TOKENS <path>/.env` first.
3. For Anthropic reached directly, `aimux profile add lane-anthropic`, then
   `aimux auth login lane-anthropic` if the flow does not complete. It uses OAuth
   and has no `.env`.
4. Run `aimux status` to confirm each Profile is authenticated, and
   `aimux doctor` to confirm its symlinks are intact. Neither costs a model call.
5. Register each Profile in `profiles.toml`, as shown below.

Every step above uses [`aimux`](https://github.com/Digital-Threads/aimux), and
none of them runs during a Dispatch. `lane` does not call `aimux` at run time and
does not read its configuration. It reads only the path you write in
`profiles.toml`, and whatever `.env` sits at that path.

## The redaction hook

This repository becomes public. An Alias names a subscription, so AGENTS.md
forbids one in a committed file. A hook enforces that rule.

Enable it once per clone:

```
git config core.hooksPath .githooks
```

Run the same check by hand at any time:

```
python3 scripts/check-redaction.py
```

## Configuration

Two TOML files, both read with `tomllib`.

`~/.config/claude-lanes/roles.toml` declares the Role Map: which axis and
which delivery each Role uses. It states no model, no Alias and no
provider — a model is resolved per Attempt from Guidance, so this file
cannot go stale when a provider changes.

A Role is named after its work, and you declare the set: `lane` validates no
Role name. The Role Map to copy and edit lives at `examples/roles.toml`, and it
is the one place this repository states a Role. See ADR 0010.

The snippets below show the syntax of each field. Every Role name in them is
fictional, so that no snippet competes with a real entry in that file.

A Role can state a width requirement and its own spend list:

```
# work whose input arrives in the conversation and cannot be read again
[roles."<a-wide-single-pass-role>"]
axis = "reasoning"
needs_width = true
min_context = 500000
single_pass = true

# work that edits code across many turns
[roles."<an-iterative-coding-role>"]
axis = "coding"
needs_width = false
single_pass = false
cost_bases = ["free", "flat_rate"]
```

Leave `needs_width` false for work that reads files, and set `single_pass` true
only where the work truly reads once. `examples/roles.toml` states why for
both.

A Role can also guard an Allowance, which is the credential a draw bills to, and
require a capability:

```
# work that cannot proceed without sight, such as a frame diff
[roles."<a-guarded-role>"]
axis = "reasoning"
requires_capabilities = ["vision"]
exclude_allowances = ["<an-allowance-to-save-for-other-work>"]
fair_use_allowances = ["<a-fair-use-allowance-you-accept>"]

  [roles."<a-guarded-role>".allowance_caps."<a-capped-allowance>"]
  max_concurrency = 2
  max_attempts = 40
  window = "24h"
```

Declare a capability where the work cannot proceed without it. A requirement
costs reach, so require what the work needs and no more.

`~/.config/claude-lanes/profiles.toml` declares the Profile registry. Each entry
states its `kind`, which says where the model list comes from:

```
[profiles.lane-proxy]
kind = "proxy"                  # models come from Guidance, per Role
path = "~/.aimux/profiles/lane-proxy"

[profiles.lane-anthropic]
kind = "direct"                 # Guidance never answers for this Profile
path = "~/.aimux/profiles/lane-anthropic"

  [[profiles.lane-anthropic.models]]
  id = "<the provider's own model id>"
  context_tokens = 200000
  cost_basis = "flat_rate"
```

A Profile reaching Anthropic directly is `direct`, not `proxy`, even though some
proxy Aliases share those model names. `kind` answers "who lists the models",
not "which endpoint is this". See
`docs/adr/0007-two-ways-to-choose-a-model.md`.

A working example lives at `examples/profiles.toml`.

## Warning: a wide model without the `[1m]` suffix needs a Single-Pass Role

Claude Code reads its context budget from the model name. So a model that holds
far more than 200,000 tokens, and carries no Wide Alias, still starts at
200,000.

`lane` raises that only by turning compaction off, and only for a Role whose work
reads once and answers once:

- A Single-Pass Role gets both width variables, set together, to the window from
  `--max-context`, then Guidance, then the Profile's declaration, then 200,000.
- An iterative Role keeps 200,000. `lane` will not disable compaction for work
  that runs many turns, because that moves the failure to a later and more
  expensive turn.
- An iterative Role that also requires width is refused with `no_route`, rather
  than given a window it cannot deliver.

A model the harness already recognises cannot be widened by the variable pair:
it knows the real window and clamps the override. Use the `[1m]` suffix instead.

The `[1m]` suffix is a harness convention, not a proxy invention. The harness reads
it from the model name and widens the budget whatever endpoint answers, so it
works on a direct Profile too. Measured 2026-07-27: a session straight to
Anthropic, on a model id ending in that suffix, held a 1,000,000-token window.

Warning: never set `CLAUDE_CODE_MAX_CONTEXT_TOKENS` in a Profile's own `.env`.
Alone it does nothing. One Profile on this machine had budgeted 200,000 tokens
for months while appearing to ask for 983,616.

## Warning: a Role decides what a Dispatch may spend

A Role declares which Cost Bases it may spend on, in its `cost_bases` key.
`lane` drops every other Route before it launches, so a Dispatch cannot reach
money the Role did not name.

The default accepts `free` and `flat_rate` only. Both cost nothing at the
margin, so they drain capacity you already paid for. Name `metered`,
`passthrough` or `unknown` to reach real or unknown money.

Measured 2026-07-27: `passthrough` is the direct-bill tier, and one trivial
Dispatch to it cost 2.93 USD.

Work stops when every Cost Basis a Role accepts is withheld. That is the
intended outcome. Widen the Role, or pass `--cost-basis` for one Dispatch, when
you decide the work is worth the money. See
`docs/adr/0006-lane-enforces-spend-and-never-optimises-a-budget.md`.

`lane` does not manage a budget. Read
`litellm-maintainer entitlements --json` for what is withheld and when it
refills.

## Warning: a Role decides which allowance a Dispatch may drain

Cost Basis answers "may I spend?". It does not answer "which credential does this
drain?". When every paid Route is a flat-rate subscription, the limit is headroom
per credential rather than money.

An Allowance is the credential a draw bills to. Two subscriptions with one vendor
are two Allowances, and one running dry says nothing about the other. Guidance
names it per Route in the forms `provider:<id>`, `pool:<name>`,
`credential:<VARIABLE>` and `alias:<alias>`; use the whole string as a key. A
Role may refuse an Allowance with `exclude_allowances`, and cap one with
`allowance_caps`. A Dispatch may pin one with `--allowance`.

Cost Basis cannot express this on its own. Two seats with one vendor report the
same basis and hold two separate ceilings.

### Warning: `fair_use: true` means name it, do not fail over into it

Guidance marks an Allowance `fair_use` when it is unmetered under a clause with
no number stating the line. Its `cost_basis` still reads what bills it, usually
`flat_rate`, because that is truthful about the money — so Cost Basis cannot
protect it. `lane` drops such a Route unless the Dispatch names the Allowance,
in the Role's `fair_use_allowances`, with `--allow-fair-use`, or by pinning it
with `--allowance`. The guard holds in Model mode too.

### Warning: `allowance_source: provider_id` means the key is coarse

An older proxy publishes no allowance key, so `lane` falls back to
`provider_id`. That names a provider and not a credential, and it collapses
every declared Route into one bucket.

Measured 2026-07-28 against such a proxy: excluding that bucket took an ordinary
Role from 58 Routes to 42, and removed two subscription seats along with the
host it was meant to protect. With the key published, refusing that host costs 4
Routes of 70. Run `lane dispatch --dry-run` and read the `allowances` rollup
first.

### Warning: an allowance cap counts this tool's Dispatches only

A Subagent, a plain `claude` session and any other client draw on the same
credential and are invisible to `lane`. So a cap is a cap on `lane`, never the
provider's ceiling, and a cap that is not reached does not prove headroom.

See `docs/adr/0008-an-allowance-is-the-unit-of-scarcity.md`.

## Warning: read `status`, not the exit code

`lane dispatch` exits 0 whenever the Dispatch ran, even when the Lane failed
and even when no Route was available. A failed Lane is data, so it is reported
in the JSON.

A non-zero exit means `lane` itself could not run: a bad Role, unreadable
configuration, or a missing Briefing.

So `if lane dispatch ...` does not catch a failed Dispatch. Read the `status`
field: `ok`, `failed` or `no_route`.

A `no_route` result carries what a replan needs — the filter that emptied the
list, the Cost Bases accepted against those offered, every withdrawn Route with
its reason, and the soonest refill time.

Each withdrawn Route also carries `not_recommended_because`. It reads `null`,
`"health"`, `"exhausted"` or `"headroom"`, and it is non-null exactly when
`recommendable` is false. `"health"` is a fact: the Offering is Excluded.
`"exhausted"` is a measured refusal: a sibling call reached the Offering and it
said no. `"headroom"` is a report, not a measurement — it comes from a
hand-mapped source, and it appears only where the operator turns
`demote_at_full` on, which defaults off. The sibling checks the three in that
order, so a fact always outranks a report. A later Reading never clears a
measured exhaustion, and a demoted Route stays reachable by its exact Alias, the
same as an exhausted one.

`lane` reads one value from the field. A Route whose only reason is `"headroom"`
stays a Candidate, and reports `recommendable: false` beside its reason. A
demotion is a report, so dropping it would refuse a Dispatch on a Reading. Every
other reason drops the Route, including `null` and a value this build does not
know. See ADR 0009.

### Warning: gate on `recommendable`, never on `available`

An Excluded Offering now stays in the proxy's configuration and only stops being
recommended. The sibling changed this because every write to that configuration
restarts the proxy and ends every session in flight, and Health State changes
its mind often.

So `available: true` beside `recommendable: false` is the ordinary case, not the
rare one. Measured 2026-08-01: 6 of 78 Routes read exactly that, and **no Route
read `available: false` at all**. A caller filtering on `available` would pick
all 6 Routes known to be failing. `lane` gates on `recommendable` and reports
`excluded` beside it.

A Route also carries `not_served_at`: when the running proxy last refused this
Alias as one it does not serve. There is no matching `served: true`, because
nothing measures the positive — the proxy states "not served" only on a failed
call. Read its age the way a Reading's age is read, and decide nothing from it.

## Warning: a Lane can run any command the operator can

A Lane runs with `bypassPermissions` by default. The print mode cannot
prompt for permission, so a narrower mode only turns a tool call into a
denied tool call; it does not make the Lane safer. A Lane can therefore
run any command the operator can run, including a command outside
`--cwd`. The worktree is the containment. The permission mode is not.

## Warning: `--accept` runs after the Lane has already edited the tree

`--accept` runs an orchestrator-supplied command in `--cwd`, after a Lane
has finished editing that tree. Choose an acceptance command that is safe
to run against a tree a Lane already changed.

## Usage

Dispatch a Lane for a Role declared in `roles.toml`:

```
lane dispatch --role implementer --brief brief.md --cwd ../work-tree --accept "pytest -x"
```

Name the model yourself, and state a window the tool cannot read:

```
lane dispatch --role planner --brief brief.md --cwd . --model <a-model-id> --max-context 983616
```

Name a chain instead, in your own failover order:

```
lane dispatch --role planner --brief brief.md --cwd . --model <first>,<second>,<third>
```

Check which Route would serve, and which credential it would draw on, without
launching anything. `--brief` is not required here: a dry run reads no
Briefing.

```
lane dispatch --role bulk --dry-run
```

It reports the resolved Route, a rollup per Allowance, and the next few Routes in
the failover order. Each Route carries its Reading, when Guidance states one:
how drawn its Allowance is, as a hand-mapped source measured it. The rollup
carries three further keys per Allowance: `headroom_used_percent_seen` (the
distinct shares its Routes reported), `routes_without_headroom` (how many
reported none) and `headroom_oldest_age_seconds` (the age of the oldest
reading). It states no single figure per Allowance, because a Sub-allowance
can bind tighter than its parent. For the window breakdown and an Allowance's
own state, read `litellm-maintainer entitlements --json`.

A dry run also reports every warning Guidance stated, under
`guidance_warnings`, and an empty list when it stated none. Read it. A stale
Reading announces itself there, and the figures never say it themselves.

Each Route carries up to three prose fields, and they answer three different
questions. `tier` names the subscription level an Allowance bills under.
`scale_note` states how big the Allowance is, where the vendor sells no level.
`draw_note` states how fast one Offering empties it, so it is the field that
tells two Routes in one pool apart. Measured 2026-07-30: one Route drew 2% of
its pool's normal rate inside a stated window, fifty times the work per unit,
while every rate field on it read `null`.

Print all three verbatim. Rank nothing by them, and parse nothing out of them.
`null` means the operator stated none, never that the terms are ordinary. Never
localise a time inside a note: one vendor stated a window in its own timezone,
where the same hours read as the middle of the night. `lane` reports all three
and ranks by none of them.

Keep a bulk batch off one allowance, or hold it to two concurrent Lanes:

```
lane dispatch --role bulk --brief brief.md --cwd . --exclude-allowance <an-allowance>
lane dispatch --role bulk --brief brief.md --cwd . --max-concurrency <an-allowance>=2
```

Reach a fair-use host, which Selection never fails over into:

```
lane dispatch --role bulk --brief brief.md --cwd . --allow-fair-use <an-allowance>
```

Require a capability the work needs. Guidance states one per model, so this
drops any Route that does not state every one:

```
lane dispatch --role reviewer --brief brief.md --cwd . --requires-capability vision
```

Check the cost of that filter before you rely on it. Measured 2026-07-28:
requiring `vision` took one Role from 58 Routes to 32 and the free pool from 22
to 6, and it changed which Route came first.

List the Lanes this machine has, and what each will accept:

```
lane profiles
```

It returns one entry per Lane, with its `kind`, its declared `models` where it
has them, and `selects_model` — either `role or caller`, or `caller` when
`--model` is required. Read it when you plan; it reports static configuration.

Each declared model reports `cost_basis_source: "operator"`. Compare a basis only
against another from the same source: Guidance can report a different basis for an
Alias of the same name, and both are right. They describe two Routes to one model,
and the strings coincide because the proxy mints passthrough Aliases matching the
real model ids. See `docs/adr/0007-two-ways-to-choose-a-model.md`.

Allow one Dispatch to spend on metered capacity:

```
lane dispatch --role reviewer --brief brief.md --cwd . --cost-basis free,flat_rate,metered
```

Dispatch a read-only review, and allow a second reader in the same tree:

```
lane dispatch --role reviewer --brief - --cwd . --allow-shared-cwd --wait
```

Verify the inputs a Briefing names, before the Run exists. Repeat the flag per
path. A missing path refuses the Dispatch and names every one that is absent:

```
lane dispatch --role bulk --brief brief.md --cwd . --require inputs/spec.md --require gates/check.py
```

Ask what a Run in flight is doing:

```
lane status <run-id>
```

It reports `turns_so_far`, `last_activity_at`, `last_event_kind`,
`driver_alive` and `worker_alive`. It states no verdict: `lane` cannot tell a
wedged Lane from a model reading a large diff, so compare `last_activity_at`
to a clock yourself. The figures come from the Lane's own event stream, which
lands in `attempt-NN.jsonl` as it arrives.

Check a Run started earlier, then list recent Runs for this path:

```
lane result <run-id>
lane list --cwd .
```

A finished Dispatch carries a `spend` block. Read `billed_usd` for money.
Every other figure there is a burn rate on an allowance already paid for:
rank on it, and never add it to `billed_usd`. A subscription night reports
`billed_usd: 0.00` however large the harness's own cost figure was.

In Model mode against a proxy Profile, the result also carries
`role_mode_would_choose` and `cheaper_recommendable_routes`. Naming a model
bypasses the cheapest-first order Guidance publishes, so those two fields state
what the Role would have picked instead. They change nothing: the Route you
named is the Route that runs.

## State of the work

`lane` is implemented. Its tests live under `tests/`; run them with
`pytest`. The ADRs record the decisions and the measurements behind the
design.

Read in this order:

1. `CONTEXT.md` for the vocabulary.
2. `docs/adr/` for the decisions and every measurement.
3. `skill/SKILL.md` for the judgement a Dispatch still needs from you.

The tool is called `lane`. It is Python, standard library only, and it
reads `litellm-maintainer guidance --json` per Attempt on a proxy Profile.
It states no model name.
