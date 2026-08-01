"""Build the small JSON document an orchestrating agent reads.

See `spec.md`, section "Output contract". A Dispatch, a Run in flight and
`lane list` all read through this module, so the shape stays in one place.

This module performs no I/O beyond writing the finished document and
reading an Attempt record back from disk. It takes a `Host` nowhere,
because building a document is a pure function over data already
gathered elsewhere.

Never put a diff, a Briefing or a Lane transcript in the document here.
Name their paths in the `paths` block instead. `ACCEPT_TAIL_CAP` bounds
the only text this module embeds: a short tail of the acceptance
command's own output.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dataclasses_field
from typing import Any, Sequence

from lane.artifact import AcceptRecord, ArtifactSummary, EMPTY_SUMMARY, is_verified
from lane.classify import Outcome
from lane.runs import Run

# A cap, in characters, on the acceptance tail embedded in the document.
# The full stdout and stderr already live in `accept.json`, named under
# `paths`; the document keeps only enough to act on at a glance.
ACCEPT_TAIL_CAP = 400

# Keys every Run document carries, whatever path produced it. A key that
# appears only on the interesting day is a key nobody writes a reader for, so
# each of these is always present and empty rather than absent. See the
# acceptance criteria in issues 04 and 05.
CHAIN_DEFAULTS: dict[str, Any] = {"chain_dropped": [], "chain_unreachable": 0}


def _with_chain(
    document: dict[str, Any], chain: dict[str, Any] | None
) -> dict[str, Any]:
    """Fill the chain keys, from the walk where it has them and empty where not."""
    document.update(CHAIN_DEFAULTS)
    if chain:
        document.update(chain)
    return document


# A Cold Result is not a fault of the Route, so it never advances the
# failover order. See CONTEXT.md, the Cold Result entry. A Dispatch that
# still succeeded needs no further Route either.
_NON_ADVANCING_CLASSES = frozenset({"ok", "cold_result"})


@dataclass(frozen=True)
class AttemptRecord:
    """One Attempt, joined from its launch data and its classified Outcome.

    `alias` and `context_tokens` name the Route this Attempt tried.
    `compaction` is the string "on" or "off": whether the compaction-off
    width lever was set for this Attempt. `artifact_empty` reports
    whether this Attempt's own launch changed a file, read before a later
    Attempt can overwrite that state.
    """

    n: int
    alias: str
    context_tokens: int | None
    # What this Attempt spent on. The orchestrator tracks burn by basis, so it
    # must see the basis and not only the number. See ADR 0006.
    cost_basis: str
    compaction: str
    outcome: Outcome
    artifact_empty: bool
    # The resolved Route, from `selection.describe_candidate`: the Allowance it
    # drew on, where that key came from, both rates and the score. A dollar
    # total alone cannot be attributed to a credential. See ADR 0008.
    route: dict[str, Any] = dataclasses_field(default_factory=dict)
    # What the walk actually decided. Never infer this from the class: a
    # denied permission, a reached cap and a non-empty Artifact all stop the
    # walk whatever the class says.
    advanced: bool = False
    stopped_because: str = ""


def attempt_advanced(klass: str) -> bool:
    """Whether an Attempt of this class could advance the failover order.

    Warning: this reads the class alone, so it is a guess. Report
    `AttemptRecord.advanced` instead, which holds what the walk decided. A
    denied permission, a reached Attempt cap and a non-empty Artifact all
    stop the walk whatever the class says.

    Kept for the case where no Decision was recorded, such as a Run read
    back from an older directory.
    """
    return klass not in _NON_ADVANCING_CLASSES


def derive_status(
    attempts: Sequence[AttemptRecord], accept: AcceptRecord | None
) -> str:
    """Derive the top-level status from the Attempts and the acceptance.

    Rule: the status reads "failed" when there is no Attempt, when the
    last Attempt did not classify as "ok", or when an acceptance command
    ran and did not pass. It reads "ok" otherwise. A Run still in flight
    never reaches this function; `report.py` reports "running" for it
    directly, because the last Attempt has not resolved yet.
    """
    if not attempts:
        return "failed"
    if attempts[-1].outcome.klass != "ok":
        return "failed"
    if accept is not None and not accept.ok:
        return "failed"
    return "ok"


def _tail(text: str, cap: int = ACCEPT_TAIL_CAP) -> str:
    """The last `cap` characters of `text`. A failure's tail end matters most."""
    return text[-cap:]


def attempt_to_dict(attempt: AttemptRecord) -> dict[str, Any]:
    """One Attempt, as the small dict the document embeds."""
    outcome = attempt.outcome
    return {
        "n": attempt.n,
        "alias": attempt.alias,
        "context_tokens": attempt.context_tokens,
        "cost_basis": attempt.cost_basis,
        "route": dict(attempt.route),
        "context_window_seen": outcome.context_window_seen,
        "compaction": attempt.compaction,
        "class": outcome.klass,
        "detail": outcome.detail,
        "artifact_empty": attempt.artifact_empty,
        "advanced": attempt.advanced,
        "stopped_because": attempt.stopped_because,
        "cost_usd": outcome.cost_usd,
        "num_turns": outcome.num_turns,
    }


def artifact_to_dict(artifact: ArtifactSummary) -> dict[str, Any]:
    """The Artifact summary, as the small dict the document embeds.

    Never include `paths`: the changed-file list can be long and can
    echo file contents through its names. Name the diff file under
    `paths` instead.
    """
    return {
        "files_changed": artifact.files_changed,
        "insertions": artifact.insertions,
        "deletions": artifact.deletions,
    }


def accept_to_dict(accept: AcceptRecord | None) -> dict[str, Any] | None:
    """The acceptance outcome, as `null` or a short dict with a capped tail."""
    if accept is None:
        return None
    return {
        "exit_code": accept.exit_code,
        "stdout_tail": _tail(accept.stdout),
        "stderr_tail": _tail(accept.stderr),
    }


def paths_for(run: Run, attempts: Sequence[AttemptRecord]) -> dict[str, Any]:
    """Where the bulk content behind this document lives on disk.

    `attempt_events` names each Attempt's event stream, one JSON object per
    line. `supervisor_log` and `supervisor_err` are named only when they
    exist, which is when the Dispatch was detached. A caller chasing a Run
    that produced nothing had no pointer to the Driver's own log before.
    """
    supervisor_log = run.directory / "supervisor.log"
    supervisor_err = run.directory / "supervisor.err"
    paths: dict[str, Any] = {
        "dir": str(run.directory),
        "briefing": str(run.briefing_path),
        "diff": str(run.artifact_path),
        "accept": str(run.accept_path),
        "result": str(run.result_path),
        "attempt_logs": {str(a.n): str(run.attempt_log_path(a.n)) for a in attempts},
        "attempt_events": {
            str(a.n): str(run.attempt_events_path(a.n)) for a in attempts
        },
    }
    if supervisor_log.exists():
        paths["supervisor_log"] = str(supervisor_log)
    if supervisor_err.exists():
        paths["supervisor_err"] = str(supervisor_err)
    return paths


def build_result(
    run: Run,
    attempts: Sequence[AttemptRecord],
    artifact: ArtifactSummary,
    accept: AcceptRecord | None,
    routes_untried: int,
    advice: Sequence[str],
    spend: dict[str, Any] | None = None,
    chain: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the finished result document for a Dispatch that ran to a stop.

    Match the shape in `spec.md`, section "Output contract": `run_id`,
    `role`, `status`, `verified`, `attempts`, `artifact`, `accept`,
    `routes_untried`, `advice`, `paths`.

    `spend` carries the Billed Draw and the Reference Burn as separate
    figures. It is a named field rather than a line of advice, because a
    caller must be able to gate on what it spent without parsing English.
    """
    return _with_chain(
        {
            "run_id": run.run_id,
            "role": run.role,
            "status": derive_status(attempts, accept),
            "verified": is_verified(accept),
            "attempts": [attempt_to_dict(a) for a in attempts],
            "artifact": artifact_to_dict(artifact),
            "accept": accept_to_dict(accept),
            "routes_untried": routes_untried,
            "advice": list(advice),
            "spend": dict(spend) if spend is not None else None,
            "paths": paths_for(run, attempts),
        },
        chain,
    )


def build_partial_result(
    run: Run,
    attempts: Sequence[AttemptRecord],
    advice: Sequence[str],
    *,
    running: bool,
    spend: dict[str, Any] | None = None,
    chain: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a document for a Run with no `result.json` yet.

    The Artifact and the acceptance outcome are not known until the
    Dispatch stops, so this reports the Attempts seen so far and marks
    the rest unresolved rather than guessing. `status` reads "running"
    while the Lane's pid is alive, and "abandoned" once it is gone with
    no result recorded.
    """
    return _with_chain(
        {
            "run_id": run.run_id,
            "role": run.role,
            "status": "running" if running else "abandoned",
            "verified": False,
            "attempts": [attempt_to_dict(a) for a in attempts],
            "artifact": artifact_to_dict(EMPTY_SUMMARY),
            "accept": None,
            "routes_untried": None,
            "advice": list(advice),
            "spend": dict(spend) if spend is not None else None,
            "paths": paths_for(run, attempts),
        },
        chain,
    )


def build_no_route_result(
    run: Run,
    attempts: Sequence[AttemptRecord],
    no_route: dict[str, Any],
    advice: Sequence[str],
    spend: dict[str, Any] | None = None,
    chain: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the document for a Dispatch that found no Route.

    `status` is `no_route`, not `failed`: nothing ran and nothing broke. The
    `no_route` block names the filter that emptied the list and carries the
    withdrawal facts, so a caller can also invalidate its other queued work.
    """
    return _with_chain(
        {
            "run_id": run.run_id,
            "role": run.role,
            "status": "no_route",
            "verified": False,
            "attempts": [attempt_to_dict(a) for a in attempts],
            "artifact": artifact_to_dict(EMPTY_SUMMARY),
            "accept": None,
            "routes_untried": 0,
            "no_route": no_route,
            "advice": list(advice),
            "spend": dict(spend) if spend is not None else None,
            "paths": paths_for(run, attempts),
        },
        chain,
    )


def write_result(run: Run, document: dict[str, Any]) -> None:
    """Write the finished document to `run.result_path`."""
    run.result_path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _attempt_record_from_dict(body: dict[str, Any]) -> AttemptRecord:
    """Build one `AttemptRecord` from a parsed `attempt-NN.record.json` body."""
    raw_outcome = body.get("outcome", {})
    outcome = Outcome(
        klass=raw_outcome.get("klass", "launch_failed"),
        detail=str(raw_outcome.get("detail", "")),
        context_window_seen=raw_outcome.get("context_window_seen"),
        cost_usd=raw_outcome.get("cost_usd"),
        num_turns=raw_outcome.get("num_turns"),
        alias_reported=raw_outcome.get("alias_reported"),
        permission_denials=list(raw_outcome.get("permission_denials", [])),
        is_error=raw_outcome.get("is_error"),
        session_id=raw_outcome.get("session_id"),
        width_shortfall=bool(raw_outcome.get("width_shortfall", False)),
    )
    return AttemptRecord(
        n=int(body["n"]),
        alias=str(body["alias"]),
        context_tokens=body.get("context_tokens"),
        cost_basis=str(body.get("cost_basis", "unknown")),
        compaction=str(body.get("compaction", "on")),
        outcome=outcome,
        artifact_empty=bool(body.get("artifact_empty", True)),
        route=dict(body.get("route") or {}),
    )


def load_attempt_records(run: Run) -> list[AttemptRecord]:
    """Read every `attempt-NN.record.json` file for a Run, in Attempt order.

    Stop at the first missing or unreadable file. A Run still in flight
    can have a half-written Attempt file; report what parsed instead of
    raising.
    """
    records: list[AttemptRecord] = []
    n = 1
    while True:
        path = run.attempt_record_path(n)
        if not path.exists():
            break
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
            records.append(_attempt_record_from_dict(body))
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            break
        n += 1
    return records
