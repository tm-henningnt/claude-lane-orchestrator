"""One Dispatch, from a Role and a Briefing to evidence.

This module joins Selection, the launcher, classification, the Artifact and
the failover walk. It owns the order those run in, and nothing else.

Warning: Selection runs again for every Attempt. A later Route can be
narrower than an earlier one, so an Attempt that reused the first Route's
Alias or environment would break the width guarantee ADR 0005 records.

A detached Dispatch does not do the work in this process. It spawns a
supervisor, which runs this same walk and writes the result. So the walk is
one code path, whether the caller waits or not.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from lane import (
    artifact,
    classify,
    failover,
    guidance,
    ledger,
    output,
    runs,
    selection,
)
from lane import config
from lane.config import Profile, Role, load_profiles, resolve_profile
from lane.errors import LaneError
from lane.host import Host
from lane.launch import launch_and_wait

EXIT_OK = 0
EXIT_CONFIG = 3
EXIT_FAILED = 4

# `RealHost.capture` reports this when a command exceeded its timeout.
TIMEOUT_EXIT = 124

# The subcommand a detached Dispatch runs in its own process.
SUPERVISE_COMMAND = "supervise"

# How many later Candidates a dry run lists. The proxy offered 58 Routes for one
# ordinary Role on 2026-07-28, and a list that long is not a plan an agent can
# read: it costs more context than the Dispatch it describes. A dry run states
# the Route that would serve, a rollup per Allowance, and this many of the
# failover order. `failover_not_shown` counts the rest, so the cap is never
# silent.
DRY_RUN_FAILOVER_CAP = 8

# Beside `cap_counts_this_tool_only`: the rules a caller needs before it reads
# a headroom figure, so it does not need to open a README to learn them.
HEADROOM_ADVISORY = (
    "Read a headroom figure by four rules. Absence means unknown; it is never"
    " free capacity. A share is scale-free: read the scale label in the `tier`"
    " or `scale_note` field beside it, because the label is often absent. A"
    " figure lags the truth: it never reserves capacity for you. A Route's"
    " figure binds that Route alone, and never its Allowance."
)

# Beside `HEADROOM_ADVISORY`: the rules for `tier`, `scale_note` and
# `draw_note`. These three answer three different questions, and a caller
# that reads only JSON needs the distinction stated once rather than learned
# by trial. This is a separate advisory, not an extension of the one above,
# because the Reading and these three fields are different concepts.
NOTES_ADVISORY = (
    "Three fields answer three different questions. `tier` names which"
    " subscription level an Allowance bills under. `scale_note` says how big"
    " an Allowance is, where the vendor sells no level. `draw_note` says how"
    " fast one Offering empties an Allowance, which is the field that tells"
    " Offerings on one pool apart. All three are prose: print them verbatim,"
    " rank nothing by them, and parse nothing out of them. `null` means the"
    " operator stated none, never that the terms are ordinary. Policy requires"
    " a note to state a time in UTC, so never localise one: one vendor stated a"
    " window in its own timezone, where the same hours read as the middle of the"
    " night."
)


@dataclass(frozen=True)
class DispatchOptions:
    """Everything the walk needs, recorded so a supervisor can reread it."""

    accept: str | None
    permission_mode: str
    max_attempts: int
    accept_timeout: float
    lane_timeout: float | None
    axis: str | None
    needs_width: bool | None
    min_context: int | None
    prefer: str | None
    # The Cost Bases this Dispatch may spend on, or None to keep the Role's.
    cost_bases: tuple[str, ...] | None
    # Model mode: the caller named the model, so nothing is scored. One id, or
    # several in failover order. Required for a direct Profile. See ADR 0007.
    models: tuple[str, ...] | None
    max_context: int | None
    # Draw only on this Allowance. The caller chose; `lane` never spreads load
    # across Allowances by itself. See ADR 0006.
    allowance: str | None
    exclude_allowances: tuple[str, ...] | None
    concurrency_caps: tuple[tuple[str, int], ...] | None
    requires_capabilities: tuple[str, ...] | None
    fair_use_allowances: tuple[str, ...] | None
    # A supervisor runs in another process, so it must read the same
    # configuration files this Dispatch read. Without these it silently
    # resolves the Role against the default files.
    roles_path: str | None
    profiles_path: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "accept": self.accept,
            "permission_mode": self.permission_mode,
            "max_attempts": self.max_attempts,
            "accept_timeout": self.accept_timeout,
            "lane_timeout": self.lane_timeout,
            "axis": self.axis,
            "needs_width": self.needs_width,
            "min_context": self.min_context,
            "prefer": self.prefer,
            "cost_bases": list(self.cost_bases) if self.cost_bases else None,
            "models": list(self.models) if self.models else None,
            "max_context": self.max_context,
            "allowance": self.allowance,
            "exclude_allowances": (
                list(self.exclude_allowances)
                if self.exclude_allowances is not None
                else None
            ),
            "concurrency_caps": (
                [list(pair) for pair in self.concurrency_caps]
                if self.concurrency_caps is not None
                else None
            ),
            "requires_capabilities": (
                list(self.requires_capabilities)
                if self.requires_capabilities is not None
                else None
            ),
            "fair_use_allowances": (
                list(self.fair_use_allowances)
                if self.fair_use_allowances is not None
                else None
            ),
            "roles_path": self.roles_path,
            "profiles_path": self.profiles_path,
        }

    @classmethod
    def from_dict(cls, body: dict[str, Any]) -> DispatchOptions:
        return cls(
            accept=body.get("accept"),
            permission_mode=str(body.get("permission_mode", "bypassPermissions")),
            max_attempts=int(body.get("max_attempts", 3)),
            accept_timeout=float(body.get("accept_timeout", 900.0)),
            lane_timeout=(
                float(body["lane_timeout"])
                if body.get("lane_timeout") is not None
                else None
            ),
            axis=body.get("axis"),
            needs_width=body.get("needs_width"),
            min_context=body.get("min_context"),
            prefer=body.get("prefer"),
            cost_bases=(
                tuple(body["cost_bases"]) if body.get("cost_bases") else None
            ),
            models=(
                tuple(body["models"]) if body.get("models") else None
            ),
            max_context=body.get("max_context"),
            allowance=body.get("allowance"),
            exclude_allowances=(
                tuple(body["exclude_allowances"])
                if body.get("exclude_allowances") is not None
                else None
            ),
            concurrency_caps=(
                tuple((str(a), int(n)) for a, n in body["concurrency_caps"])
                if body.get("concurrency_caps") is not None
                else None
            ),
            requires_capabilities=(
                tuple(body["requires_capabilities"])
                if body.get("requires_capabilities") is not None
                else None
            ),
            fair_use_allowances=(
                tuple(body["fair_use_allowances"])
                if body.get("fair_use_allowances") is not None
                else None
            ),
            roles_path=body.get("roles_path"),
            profiles_path=body.get("profiles_path"),
        )


def _parse_cost_bases(raw: str | None) -> tuple[str, ...] | None:
    """Read `--cost-basis free,flat_rate` into a tuple. None means no override."""
    if not raw:
        return None
    values = tuple(part.strip() for part in raw.split(",") if part.strip())
    unknown = [v for v in values if v not in config.VALID_COST_BASES]
    if unknown:
        raise config.ConfigError(
            f"unknown cost basis {', '.join(unknown)};"
            f" use values from {', '.join(config.VALID_COST_BASES)}"
        )
    return values or None


def _parse_list(raw: str | None) -> tuple[str, ...] | None:
    """Read a comma-separated flag. None means no override; () means empty."""
    if raw is None:
        return None
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _parse_concurrency(raw: list[str] | None) -> tuple[tuple[str, int], ...] | None:
    """Read every `--max-concurrency ALLOWANCE=N` into pairs."""
    if not raw:
        return None
    pairs: list[tuple[str, int]] = []
    for item in raw:
        allowance, _, count = item.partition("=")
        allowance = allowance.strip()
        if not allowance or not count.strip().isdigit():
            raise config.ConfigError(
                f"--max-concurrency {item!r} is not ALLOWANCE=N; write for "
                "example --max-concurrency my-seat=2"
            )
        value = int(count)
        if value < 1:
            raise config.ConfigError(
                f"--max-concurrency {item!r} needs a positive N. To refuse an "
                "allowance outright use --exclude-allowance."
            )
        pairs.append((allowance, value))
    return tuple(pairs)


def _caps_with_concurrency(
    role: Role, pairs: tuple[tuple[str, int], ...] | None
) -> tuple[config.AllowanceCap, ...] | None:
    """Merge `--max-concurrency` into the Role's own caps.

    A flag for an Allowance the Role already caps replaces that cap's
    concurrency and keeps its Attempt window. A flag for a new Allowance adds a
    cap holding concurrency alone.
    """
    if pairs is None:
        return None
    merged = {cap.allowance: cap for cap in role.allowance_caps}
    for allowance, count in pairs:
        existing = merged.get(allowance)
        if existing is None:
            merged[allowance] = config.AllowanceCap(
                allowance=allowance, max_concurrency=count
            )
        else:
            merged[allowance] = dataclasses.replace(
                existing, max_concurrency=count
            )
    return tuple(merged.values())


def _compaction_of(candidate: selection.Candidate) -> str:
    """Whether this Candidate runs with compaction. One reader, one answer."""
    return "off" if candidate.env else "on"


def read_briefing(source: str) -> str:
    """Read the Briefing from a file, or from stdin when the source is `-`."""
    if source == "-":
        return sys.stdin.read()
    return Path(source).read_text(encoding="utf-8")


def _apply_overrides(role: Role, options: DispatchOptions) -> Role:
    """Let a per-Dispatch flag beat the Role Map."""
    return role.overridden(
        axis=options.axis,
        needs_width=options.needs_width,
        min_context=options.min_context,
        prefer=options.prefer,
        cost_bases=options.cost_bases,
        exclude_allowances=options.exclude_allowances,
        allowance_caps=_caps_with_concurrency(role, options.concurrency_caps),
        requires_capabilities=options.requires_capabilities,
        fair_use_allowances=options.fair_use_allowances,
    )


def _write_attempt_record(
    run: runs.Run,
    number: int,
    candidate: selection.Candidate,
    outcome: classify.Outcome,
    artifact_empty: bool,
) -> None:
    """Record this tool's own view of one Attempt."""
    body = {
        "n": number,
        "alias": candidate.alias,
        "context_tokens": candidate.route.context_tokens,
        "cost_basis": candidate.route.cost_basis,
        "route": selection.describe_candidate(candidate),
        "compaction": _compaction_of(candidate),
        "artifact_empty": artifact_empty,
        "outcome": {
            "klass": outcome.klass,
            "detail": outcome.detail,
            "context_window_seen": outcome.context_window_seen,
            "cost_usd": outcome.cost_usd,
            "num_turns": outcome.num_turns,
            "alias_reported": outcome.alias_reported,
            "permission_denials": list(outcome.permission_denials),
            "is_error": outcome.is_error,
            "session_id": outcome.session_id,
            "width_shortfall": outcome.width_shortfall,
        },
    }
    run.attempt_record_path(number).write_text(
        json.dumps(body, indent=2) + "\n", encoding="utf-8"
    )


def execute_walk(
    host: Host,
    run: runs.Run,
    role: Role,
    profile: Profile,
    options: DispatchOptions,
    baseline: runs.Baseline,
    briefing: str,
) -> dict[str, Any]:
    """Run the Attempts, then judge the Artifact. Return the result document."""
    attempts: list[output.AttemptRecord] = []
    advice_extra: list[str] = []
    index = 0
    number = 0
    summary = artifact.EMPTY_SUMMARY
    accept_record: artifact.AcceptRecord | None = None
    candidates: list[selection.Candidate] = []

    while True:
        number += 1
        # Selection runs again here on purpose. A later Route can differ in
        # width, so every Attempt derives its own Alias and environment.
        try:
            if options.models is not None:
                # Model mode. The caller chose, and the order it named is the
                # failover order. Nothing here scores or re-sorts.
                answer = (
                    None
                    if profile.is_direct
                    else guidance.fetch_guidance(
                        host, role.axis, prefer=role.prefer
                    )
                )
                candidates = selection.candidates_for_named_models(
                    model_ids=options.models,
                    role=role,
                    profile=profile,
                    answer=answer,
                    max_context=options.max_context,
                    allowance=options.allowance,
                )
                candidate = selection.candidate_at(candidates, index)
            else:
                if profile.is_direct:
                    raise selection.NoRoute(
                        f"no route: profile {profile.name!r} is direct, so "
                        "Guidance cannot score it. Name the model with "
                        "--model. See ADR 0007.",
                        filter_name="direct_profile_needs_a_model",
                    )
                candidates = selection.select_for_role(
                    host, role, allowance=options.allowance
                )
                candidate = selection.candidate_at(candidates, index)
        except selection.NoRoute as exc:
            # Nothing is broken. The world has no capacity this Role accepts.
            # Report it with the facts a caller needs to replan its other
            # queued work, and write a result so the Run is complete.
            document = output.build_no_route_result(
                run, attempts, exc.as_dict(), ledger.build_advice(host)
            )
            output.write_result(run, document)
            return document

        launch, captured = launch_and_wait(
            host,
            run=run,
            attempt=number,
            profile=profile,
            candidate=candidate,
            permission_mode=options.permission_mode,
            briefing=briefing,
            accept_cmd=options.accept,
            timeout=options.lane_timeout,
        )
        if launch.dropped_lone_override:
            advice_extra.append(
                "a Profile set the context override with no partner;"
                " it was dropped and gave no extra width"
            )

        claimed = candidate.window or 0
        outcome = classify.classify(
            captured.stdout,
            claimed_context_window=claimed,
            timed_out=captured.exit_code == TIMEOUT_EXIT,
        )
        summary = artifact.capture_artifact(host, run, baseline)
        _write_attempt_record(run, number, candidate, outcome, summary.empty)
        # Record the Allowance this Attempt drew on, so a later Dispatch can
        # count draws per credential. See ADR 0008.
        ledger.record_attempt_cost(
            run.run_id,
            outcome.cost_usd or 0.0,
            allowance=candidate.route.allowance,
            at=host.now(),
        )

        if artifact.cold_result_warning(
            summary, lane_reported_success=outcome.klass == "ok"
        ):
            advice_extra.append(
                f"attempt {number} reported success and changed nothing;"
                " read that as a Cold Result"
            )

        if outcome.width_shortfall:
            advice_extra.append(
                f"attempt {number} budgeted"
                f" {outcome.context_window_seen} of a claimed {claimed}"
            )

        # Warning: in a directory that is no git repository, nothing can
        # prove the Attempt wrote nothing. Treat it as if it wrote, so the
        # gate holds and no second Attempt builds on unknown work.
        provably_empty = summary.empty and baseline.is_repo

        decision = failover.decide(
            outcome_class=outcome.klass,
            artifact_empty=provably_empty,
            candidates=candidates,
            current_index=index,
            attempts_made=number,
            max_attempts=options.max_attempts,
        )
        attempts.append(
            output.AttemptRecord(
                n=number,
                alias=candidate.alias,
                context_tokens=candidate.route.context_tokens,
                cost_basis=candidate.route.cost_basis,
                route=selection.describe_candidate(candidate),
                compaction=_compaction_of(candidate),
                outcome=outcome,
                artifact_empty=provably_empty,
                advanced=decision.advance,
                stopped_because="" if decision.advance else decision.reason,
            )
        )
        if not baseline.is_repo and not decision.advance and summary.empty:
            # Say the true reason. The gate held because nothing could prove
            # the Attempt wrote nothing, not because it wrote something.
            decision = failover.Decision(
                False,
                "the working directory is no git repository, so no Attempt "
                "can be proved to have written nothing",
            )

        if not decision.advance or decision.next_index is None:
            advice_extra.append(f"attempt {number} stopped: {decision.reason}")
            break
        index = decision.next_index

    if options.accept is not None:
        accept_record = artifact.run_acceptance(
            host,
            run,
            shlex.split(options.accept),
            timeout=options.accept_timeout,
        )

    ledger.mark_abandoned(host)
    spent = sum(record.outcome.cost_usd or 0.0 for record in attempts)
    advice = ledger.build_advice(host, dispatch_cost_usd=spent) + advice_extra
    document = output.build_result(
        run,
        attempts,
        summary,
        accept_record,
        failover.routes_untried(candidates, number),
        advice,
    )
    output.write_result(run, document)
    return document


def dry_run(
    host: Host,
    role: Role,
    profile: Profile,
    options: DispatchOptions,
) -> dict[str, Any]:
    """Resolve the Route this Dispatch would use, and report what it would draw.

    Runs Selection and stops. Writes no Run, records no ledger row, launches
    nothing and spends nothing.

    `resolved` holds the Candidate list in failover order, so the first entry is
    the Route that would serve. Each entry states its Allowance, where that key
    came from, both rates and the score.

    Warning: this reports the Reading each Route's Guidance answer stated, and
    it reads that Reading, but decides nothing from it. `lane` never sorts,
    demotes or refuses a Route on one. Read
    `litellm-maintainer entitlements --json` for the window breakdown behind a
    Reading and for the Allowance's own state; this tool fetches neither one.
    Pacing a plan against that state belongs to the caller. See ADR 0006 and
    ADR 0009.

    `guidance_warnings` carries every warning Guidance stated on this axis, in
    the order Guidance stated them, on both the success path and the
    `no_route` path. Guidance uses this to report a stale source, among other
    things: a Route can be current while the figure behind it is hours old, and
    a dry run that dropped this list before would surface neither fact. It is
    always a list, empty or not, never an absent key, and empty on a direct
    Profile because Guidance never scores one.
    """
    document: dict[str, Any] = {
        "status": "dry_run",
        "role": role.name,
        "profile": profile.name,
        "axis": role.axis,
        "accepted_cost_bases": sorted(role.cost_bases),
        "excluded_allowances": sorted(role.exclude_allowances),
        "pinned_allowance": options.allowance,
        "required_capabilities": sorted(role.requires_capabilities),
        "named_fair_use_allowances": sorted(role.fair_use_allowances),
        "allowance_caps": [
            dataclasses.asdict(cap) for cap in role.allowance_caps
        ],
        "cap_counts_this_tool_only": (
            "An allowance cap counts this tool's own Dispatches. A Subagent, a"
            " plain `claude` session and any other client draw on the same"
            " credential and are invisible here, so a cap that is not reached"
            " does not prove headroom."
        ),
        "allowance_state_from": "litellm-maintainer entitlements --json",
        "headroom_advisory": HEADROOM_ADVISORY,
        "notes_advisory": NOTES_ADVISORY,
    }
    try:
        if options.models is not None:
            # `answer` is `None` on a direct Profile: there is no Guidance
            # document to read a warning from, because Guidance cannot score a
            # direct Profile at all. See ADR 0007.
            answer = (
                None
                if profile.is_direct
                else guidance.fetch_guidance(host, role.axis, prefer=role.prefer)
            )
            candidates = selection.candidates_for_named_models(
                model_ids=options.models,
                role=role,
                profile=profile,
                answer=answer,
                max_context=options.max_context,
                allowance=options.allowance,
            )
            document["mode"] = "model"
        else:
            if profile.is_direct:
                raise selection.NoRoute(
                    f"no route: profile {profile.name!r} is direct, so "
                    "Guidance cannot score it. Name the model with --model. "
                    "See ADR 0007.",
                    filter_name="direct_profile_needs_a_model",
                )
            # Fetch Guidance here, rather than through `select_for_role`, so
            # this function keeps the answer and can read its `warnings`. A
            # second, separate fetch would call Guidance twice for no reason.
            answer = guidance.fetch_guidance(host, role.axis, prefer=role.prefer)
            candidates = selection.select_candidates(
                answer, role, host=host, allowance=options.allowance
            )
            document["mode"] = "role"
    except selection.NoRoute as exc:
        document["status"] = "no_route"
        document["no_route"] = exc.as_dict()
        # Same key, same shape, as the success path below: a caller reads
        # `guidance_warnings` one way whether the Dispatch resolved a Route or
        # refused. Empty on a direct Profile: Guidance never answered.
        document["guidance_warnings"] = list(exc.warnings)
        return document

    # Empty on a direct Profile: `answer` is `None` there, because Guidance
    # cannot score a direct Profile. See ADR 0007.
    document["guidance_warnings"] = list(answer.warnings) if answer else []

    document["resolved"] = selection.describe_candidate(candidates[0])
    document["routes_available"] = len(candidates)
    document["allowances"] = _allowance_rollup(candidates)
    shown = candidates[1 : 1 + DRY_RUN_FAILOVER_CAP]
    document["failover"] = [_brief_candidate(c) for c in shown]
    hidden = max(0, len(candidates) - 1 - len(shown))
    if hidden:
        # Say what was dropped. A truncated list that does not say so reads as
        # the whole failover order.
        document["failover_not_shown"] = hidden
    return document


def _brief_candidate(candidate: selection.Candidate) -> dict[str, Any]:
    """One later Candidate, in the few fields a failover order needs.

    `headroom` and `tier` carry the same shape and the same key names as
    `selection.describe_candidate`. One datum has one shape, so a caller reads
    it with one code path whether it came from `resolved` or from here.

    `draw_note` and `scale_note` are included too, despite this function's
    whole purpose being to stay compact. A `draw_note` is rare and short:
    measured live, 1 Route of 79 carries one, at 327 characters. That is the
    field that distinguishes Routes inside one pool, so dropping it here would
    hide the one signal a failover reader most needs.
    """
    route = candidate.route
    return {
        "alias": candidate.alias,
        "allowance": route.allowance,
        "cost_basis": route.cost_basis,
        "output_usd_per_1m_tokens": route.output_usd_per_1m_tokens,
        "score": route.score,
        "window": candidate.window,
        "headroom": route.headroom,
        "tier": route.tier,
        "scale_note": route.scale_note,
        "draw_note": route.draw_note,
    }


def _allowance_rollup(
    candidates: Sequence[selection.Candidate],
) -> list[dict[str, Any]]:
    """How much of the failover order each Allowance holds.

    This is the view the reported gap asked for: not "may I spend?" but "which
    of my credentials would this draw on?". It answers for this Dispatch only.

    It also reports the Reading each member Candidate's Route stated. `lane`
    reads that Reading and decides nothing from it: it never sorts, demotes or
    refuses a Route on one. Read `litellm-maintainer entitlements --json` for
    the window breakdown behind a Reading and for the Allowance's own state;
    this tool fetches neither one. See ADR 0006 and ADR 0009.

    It states no single figure for the Allowance from that Reading: no
    minimum, no maximum, no average. `output_usd_per_1m_tokens_min` and `_max`
    above set that precedent for a rate. This rollup does not follow it, for
    two measured reasons. A Sub-allowance binds only for its own Route, so the
    worst figure on an Allowance is not the Allowance's ceiling. And an
    Allowance can hold Routes that report a figure beside Routes that report
    none, as one free plan does on every axis, because that plan slots one
    quota per model and some models hold no slot.

    Every member here is a surviving Candidate, so every member is admitted
    and callable. This rollup cannot read full while the capacity works, and
    it must say so: the sibling project warns the reader of its own Allowance
    rollup about exactly that trap, and this rollup cannot inherit that
    warning by staying silent.
    """
    order: list[str] = []
    grouped: dict[str, list[selection.Candidate]] = {}
    for candidate in candidates:
        key = candidate.route.allowance
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(candidate)
    rollup: list[dict[str, Any]] = []
    for key in order:
        members = grouped[key]
        rates = [
            c.route.output_usd_per_1m_tokens
            for c in members
            if c.route.output_usd_per_1m_tokens is not None
        ]
        # A Reading is an opaque mapping. Read it defensively: a member can
        # carry no Reading at all, or a Reading missing the sub-key this
        # build names.
        readings = [
            c.route.headroom for c in members if c.route.headroom is not None
        ]
        used_percents = sorted(
            {
                reading.get("used_percent")
                for reading in readings
                if reading.get("used_percent") is not None
            }
        )
        ages = [
            reading.get("age_seconds")
            for reading in readings
            if reading.get("age_seconds") is not None
        ]
        rollup.append(
            {
                "allowance": key,
                "allowance_source": members[0].route.allowance_source,
                "routes": len(members),
                "first_at_index": candidates.index(members[0]),
                "cost_bases": sorted({c.route.cost_basis for c in members}),
                "output_usd_per_1m_tokens_min": min(rates) if rates else None,
                "output_usd_per_1m_tokens_max": max(rates) if rates else None,
                "headroom_used_percent_seen": used_percents,
                "routes_without_headroom": sum(
                    1 for c in members if c.route.headroom is None
                ),
                "headroom_oldest_age_seconds": max(ages) if ages else None,
            }
        )
    return rollup


def _spawn_supervisor(host: Host, run: runs.Run) -> int:
    """Start the process that runs the walk for a detached Dispatch."""
    cmd = [sys.executable, "-m", "lane.cli", SUPERVISE_COMMAND, run.run_id]
    return host.spawn_detached(
        cmd,
        env=dict(os.environ),
        cwd=run.cwd,
        stdin="",
        stdout_path=run.directory / "supervisor.log",
        stderr_path=run.directory / "supervisor.err",
    )


def run_dispatch(args: argparse.Namespace, host: Host, role: Role) -> int:
    """Create the Run, then either walk it here or hand it to a supervisor."""
    profile = resolve_profile(load_profiles(args.profiles), args.profile)
    options = DispatchOptions(
        accept=args.accept,
        permission_mode=args.permission_mode,
        max_attempts=args.max_attempts,
        accept_timeout=args.accept_timeout,
        lane_timeout=args.lane_timeout,
        axis=args.axis,
        needs_width=args.needs_width,
        min_context=args.min_context,
        prefer=args.prefer,
        cost_bases=_parse_cost_bases(args.cost_basis),
        models=_parse_list(args.model),
        max_context=args.max_context,
        allowance=args.allowance,
        exclude_allowances=_parse_list(args.exclude_allowance),
        concurrency_caps=_parse_concurrency(args.max_concurrency),
        requires_capabilities=_parse_list(args.requires_capability),
        fair_use_allowances=_parse_list(args.allow_fair_use),
        roles_path=str(args.roles) if args.roles else None,
        profiles_path=str(args.profiles) if args.profiles else None,
    )
    role = _apply_overrides(role, options)

    if args.dry_run:
        # Resolve and report. No Run directory, no ledger row, no launch. The
        # Briefing is not read either: a dry run answers which Route would
        # serve, and that answer does not depend on the text.
        _emit(dry_run(host, role, profile, options), args.format)
        return EXIT_OK

    briefing = read_briefing(args.brief)
    run = runs.create_run(
        host,
        role=role.name,
        cwd=args.cwd,
        profile=profile.name,
        briefing=briefing,
        options=options.as_dict(),
        allow_shared_cwd=args.allow_shared_cwd,
    )
    ledger.record_run(run, pid=None)
    baseline = _load_baseline(run)

    if args.wait:
        document = execute_walk(
            host, run, role, profile, options, baseline, briefing
        )
    else:
        pid = _spawn_supervisor(host, run)
        _record_pid(run, pid)
        ledger.record_run(run, pid=pid)
        document = output.build_partial_result(
            run, [], ledger.build_advice(host), running=True
        )

    _emit(document, args.format)
    return EXIT_OK


def _load_baseline(run: runs.Run) -> runs.Baseline:
    body = json.loads(run.baseline_path.read_text(encoding="utf-8"))
    return runs.Baseline(
        is_repo=bool(body.get("is_repo")),
        head=body.get("head"),
        dirty=tuple(body.get("dirty") or ()),
    )


def _record_pid(run: runs.Run, pid: int) -> None:
    body = json.loads(run.meta_path.read_text(encoding="utf-8"))
    body["pid"] = pid
    run.meta_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def _emit(document: dict[str, Any], fmt: str) -> None:
    from lane.report import render

    print(render(document, fmt))


def supervise(run_id: str, host: Host) -> int:
    """Run the walk for a Dispatch that was detached.

    The Run directory already holds the Role, the options and the Briefing,
    so this process needs only the run id.
    """
    run = runs.load_run(run_id)
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    options = DispatchOptions.from_dict(meta.get("options") or {})

    from lane.config import load_roles, resolve_role

    roles_path = Path(options.roles_path) if options.roles_path else None
    profiles_path = Path(options.profiles_path) if options.profiles_path else None
    role = _apply_overrides(
        resolve_role(load_roles(roles_path), run.role), options
    )
    profile = resolve_profile(load_profiles(profiles_path), run.profile)
    briefing = run.briefing_path.read_text(encoding="utf-8")
    try:
        execute_walk(
            host, run, role, profile, options, _load_baseline(run), briefing
        )
    except LaneError as exc:
        # Nobody watches a supervisor. Without this the Run holds no result
        # and the orchestrator learns only that it was abandoned.
        _write_failure(run, exc)
        return EXIT_FAILED
    return EXIT_OK


def _write_failure(run: runs.Run, exc: Exception) -> None:
    """Record a fault that stopped the walk, so the Run still has a result."""
    document = output.build_partial_result(run, [], [], running=False)
    document["status"] = "failed"
    document["error"] = f"{type(exc).__name__}: {exc}"
    output.write_result(run, document)
