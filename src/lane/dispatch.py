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
import json
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    # Model mode: the caller named the model, so nothing is scored. Required
    # for a direct Profile. See ADR 0007.
    model: str | None
    max_context: int | None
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
            "model": self.model,
            "max_context": self.max_context,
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
            model=body.get("model"),
            max_context=body.get("max_context"),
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
            if options.model is not None:
                # Model mode. The caller chose, so there is one Candidate and
                # no failover order to walk.
                answer = (
                    None
                    if profile.is_direct
                    else guidance.fetch_guidance(
                        host, role.axis, prefer=role.prefer
                    )
                )
                candidate = selection.candidate_for_named_model(
                    model_id=options.model,
                    role=role,
                    profile=profile,
                    answer=answer,
                    max_context=options.max_context,
                )
                candidates = [candidate]
            else:
                if profile.is_direct:
                    raise selection.NoRoute(
                        f"no route: profile {profile.name!r} is direct, so "
                        "Guidance cannot score it. Name the model with "
                        "--model. See ADR 0007.",
                        filter_name="direct_profile_needs_a_model",
                    )
                candidates = selection.select_for_role(host, role)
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
        ledger.record_attempt_cost(run.run_id, outcome.cost_usd or 0.0)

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
    briefing = read_briefing(args.brief)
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
        model=args.model,
        max_context=args.max_context,
        roles_path=str(args.roles) if args.roles else None,
        profiles_path=str(args.profiles) if args.profiles else None,
    )
    role = _apply_overrides(role, options)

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
