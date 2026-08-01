"""The `status`, `result` and `list` command entry points.

The reader is an orchestrating agent, not a person at a terminal, so the
default output is JSON. `--format text` renders the same document for a
person. See `spec.md`, section "Output contract", and ticket 09.

A failed Dispatch is data, not a fault of `lane`. An unknown run id, or a
Run this process cannot read, is a fault of the caller's input, so those
paths return a non-zero exit code.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lane.ledger import build_advice
from lane.output import load_attempt_records, build_partial_result
from lane.progress import read_progress
from lane.runs import (
    Run,
    UnknownRun,
    is_in_flight,
    load_run,
    read_meta_pids,
    runs_root,
)
from lane.host import Host

EXIT_OK = 0
EXIT_NOT_FOUND = 1

# The directory `runs_root` also holds. It names no Run.
_RESERVED_ENTRIES = {"latest-by-cwd"}


def _print(document: object, *, fmt: str) -> None:
    if fmt == "json":
        print(_render_json(document))
        return
    print(_format_text(document))


def render(document: object, fmt: str) -> str:
    """Render a document for the caller. JSON is the default, for an agent."""
    if fmt == "text":
        return _format_text(document)
    return _render_json(document)


def _render_json(document: object) -> str:
    """Render one JSON object with one line per top-level key.

    A nested value (the Attempt list, the `paths` block) renders compact
    on that one line. This keeps a failed Dispatch's document short: a
    reader counts a handful of lines, not one line per Attempt field,
    while every byte of the document stays valid, parseable JSON.
    """
    if not isinstance(document, dict):
        return json.dumps(document, indent=2, sort_keys=True, default=str)
    keys = list(document.keys())
    lines = ["{"]
    for index, key in enumerate(keys):
        rendered = json.dumps(document[key], separators=(", ", ": "), default=str)
        comma = "," if index < len(keys) - 1 else ""
        lines.append(f"  {json.dumps(key)}: {rendered}{comma}")
    lines.append("}")
    return "\n".join(lines)


def _format_text(document: object) -> str:
    """Recognise a document shape and render it. Fall back to JSON.

    A shape this function does not recognise must never reach
    `_format_run_text`: that renderer demands fields a Run document holds
    and no other document does, and a missing field raises. So the
    fallback for an unrecognised shape is JSON, not the Run renderer.
    """
    if isinstance(document, dict) and "runs" in document:
        return _format_list_text(document)
    if isinstance(document, dict) and "run_id" in document:
        return _format_run_text(document)
    if isinstance(document, dict) and document.get("status") in (
        "dry_run",
        "no_route",
    ):
        return _format_dry_run_text(document)
    return _render_json(document)


def _format_run_text(document: dict[str, Any]) -> str:
    lines = [
        f"run {document['run_id']} role={document['role']} "
        f"status={document['status']} verified={document['verified']}",
    ]
    for attempt in document["attempts"]:
        lines.append(
            f"  attempt {attempt['n']}: alias={attempt['alias']} "
            f"class={attempt['class']} detail={attempt['detail']!r} "
            f"advanced={attempt['advanced']}"
        )
    artifact = document["artifact"]
    lines.append(
        f"artifact: files_changed={artifact['files_changed']} "
        f"insertions={artifact['insertions']} deletions={artifact['deletions']}"
    )
    accept = document["accept"]
    if accept is None:
        lines.append("accept: none")
    else:
        lines.append(f"accept: exit_code={accept['exit_code']}")
    lines.append(f"routes_untried: {document['routes_untried']}")
    lines.extend(_format_progress(document))
    for note in document["advice"]:
        lines.append(f"advice: {note}")
    lines.append(f"dir: {document['paths']['dir']}")
    return "\n".join(lines)


def _format_progress(document: dict[str, Any]) -> list[str]:
    """Render the Progress Record for a person, with no verdict.

    An absent figure renders as `unknown` and never as `0`, for the same
    reason a Reading does: absence means unmeasured. No line here says
    stalled, stuck or healthy. Reading the age against a clock is the
    caller's job, and `lane` will not pretend to do it.
    """
    record = document.get("progress")
    if not isinstance(record, dict):
        return []
    turns = record.get("turns_so_far")
    last = record.get("last_activity_at")
    age = document.get("last_activity_age_seconds")
    lines = [
        f"progress: attempt={record.get('attempt')}"
        f" turns_so_far={'unknown' if turns is None else turns}"
        f" last_activity_at={'unknown' if last is None else last}"
        f" last_activity_age={_format_age(age)}"
        f" last_event={record.get('last_event_kind') or 'unknown'}"
    ]
    driver_alive = document.get("driver_alive")
    worker_alive = document.get("worker_alive")
    lines.append(
        "alive: driver="
        + ("unknown" if driver_alive is None else str(driver_alive))
        + " worker="
        + ("unknown" if worker_alive is None else str(worker_alive))
    )
    return lines


def _format_list_text(document: dict[str, Any]) -> str:
    lines = []
    for entry in document["runs"]:
        cwd_note = "" if entry["cwd_exists"] else " (cwd missing)"
        lines.append(
            f"{entry['run_id']}  {entry['status']:<9} role={entry['role']} "
            f"alias={entry['alias']} age={entry['age_seconds']:.0f}s"
            f"{cwd_note}"
        )
    for note in document["skipped"]:
        lines.append(f"skipped: {note}")
    if not lines:
        lines.append("no Runs recorded")
    return "\n".join(lines)


def _format_age(age_seconds: object) -> str:
    """Render the age of a Reading. Never hide it behind the figure."""
    if age_seconds is None:
        return "unknown"
    if isinstance(age_seconds, (int, float)):
        return f"{age_seconds:.0f}s"
    return str(age_seconds)


def _format_reading(headroom: object, tier: object) -> str:
    """Render a Reading the three ways the ticket names.

    An absent Reading renders as the word `unknown`. It never renders as
    `0%`: absence means unmeasured, not free capacity. A present Reading
    with no scale label says so, because that is the common case, not the
    edge case. This function invents no threshold and no warning; it
    states the figure Guidance sent and nothing else.
    """
    if not isinstance(headroom, dict):
        return "reading: unknown"
    used_percent = headroom.get("used_percent")
    age = _format_age(headroom.get("age_seconds"))
    figure = "unknown" if used_percent is None else f"{used_percent}%"
    if tier is not None:
        return f"reading: {figure} (scale: {tier}, age: {age})"
    return f"reading: {figure} (scale not stated, age: {age})"


def _format_brief_candidate(candidate: dict[str, Any]) -> str:
    return (
        f"  failover: alias={candidate.get('alias')} "
        f"allowance={candidate.get('allowance')} "
        f"cost_basis={candidate.get('cost_basis')} "
        f"{_format_reading(candidate.get('headroom'), candidate.get('tier'))}"
    )


def _format_notes(candidate: dict[str, Any]) -> list[str]:
    """Render `scale_note` and `draw_note`, each verbatim on its own line.

    Print a note in full: never truncate, wrap with an ellipsis, summarise or
    reformat one. Omit the line entirely when a note is absent, rather than
    printing a placeholder. A dry run can list many Routes, and an empty line
    per absent note on every one of them would bury the report.
    """
    lines = []
    scale_note = candidate.get("scale_note")
    if scale_note is not None:
        lines.append(f"  scale_note: {scale_note}")
    draw_note = candidate.get("draw_note")
    if draw_note is not None:
        lines.append(f"  draw_note: {draw_note}")
    return lines


def _format_allowance_rollup(entry: dict[str, Any]) -> str:
    seen = entry.get("headroom_used_percent_seen") or []
    seen_text = ", ".join(f"{value}%" for value in seen) if seen else "none seen"
    return (
        f"  allowance {entry.get('allowance')}"
        f" (source={entry.get('allowance_source')}):"
        f" routes={entry.get('routes')}"
        f" cost_bases={','.join(entry.get('cost_bases', []))}"
        f" headroom_seen=[{seen_text}]"
        f" routes_without_headroom={entry.get('routes_without_headroom')}"
        f" headroom_oldest_age={_format_age(entry.get('headroom_oldest_age_seconds'))}"
    )


def _format_no_route(no_route: dict[str, Any]) -> list[str]:
    lines = [f"no route: {no_route.get('detail', 'no detail given')}"]
    withdrawn = no_route.get("withdrawn") or []
    if withdrawn:
        lines.append(f"withdrawn: {len(withdrawn)}")
    refill = no_route.get("earliest_refill_at")
    if refill is not None:
        lines.append(f"earliest_refill_at: {refill}")
    return lines


def _format_dry_run_text(document: dict[str, Any]) -> str:
    """Render a dry run, or the no-route document a dry run returns instead.

    Read every Reading defensively: it is an opaque mapping and Selection
    does not guarantee any key inside it. Invent no threshold, no colour
    and no warning; state what Selection resolved and nothing else.
    """
    lines = [
        f"dry run: role={document.get('role')} profile={document.get('profile')}"
        f" mode={document.get('mode', 'unknown')}"
    ]
    if document.get("status") == "no_route" or "resolved" not in document:
        no_route = document.get("no_route") or {}
        lines.extend(_format_no_route(no_route))
        return "\n".join(lines)

    resolved = document["resolved"]
    lines.append(
        f"resolved: alias={resolved.get('alias')} "
        f"allowance={resolved.get('allowance')} "
        f"cost_basis={resolved.get('cost_basis')}"
    )
    lines.append(f"  {_format_reading(resolved.get('headroom'), resolved.get('tier'))}")
    lines.extend(_format_notes(resolved))
    lines.append(f"routes_available: {document.get('routes_available')}")

    for entry in document.get("allowances", []):
        lines.append(_format_allowance_rollup(entry))

    for candidate in document.get("failover", []):
        lines.append(_format_brief_candidate(candidate))
        lines.extend(_format_notes(candidate))
    hidden = document.get("failover_not_shown")
    if hidden:
        lines.append(f"failover_not_shown: {hidden}")

    return "\n".join(lines)


def report_run(args: argparse.Namespace, host: Host) -> int:
    """Report a Run for both the `status` and the `result` command.

    Print the finished document when `result.json` exists. Otherwise
    print what is known from the Attempts recorded so far, and say
    whether the Lane is still running. An unknown run id is an error.
    """
    try:
        run = load_run(args.run_id)
    except UnknownRun as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return EXIT_NOT_FOUND

    if run.result_path.exists():
        document = json.loads(run.result_path.read_text(encoding="utf-8"))
        _print(document, fmt=args.format)
        return EXIT_OK

    attempts = load_attempt_records(run)
    running = is_in_flight(run.directory, host)
    advice = build_advice(host)
    document = build_partial_result(run, attempts, advice, running=running)
    document.update(_progress_report(run, host))
    _print(document, fmt=args.format)
    return EXIT_OK


def _progress_report(run: Run, host: Host) -> dict[str, Any]:
    """What this Run states about an Attempt still in flight.

    Warning: every figure here is stated and none is judged. There is no
    `stalled` field and no threshold, because `lane` cannot tell a wedged Lane
    from a model reading a large diff, and the first false positive would be
    its own. Compare `last_activity_at` to a clock yourself. This is the rule
    ADR 0009 set for a Reading.

    Reached only while `result.json` is absent, so a finished Run states its
    Result and never a Progress Record.
    """
    pids = read_meta_pids(run.directory)
    driver_pid = pids["driver_pid"]
    worker_pid = pids["worker_pid"]
    record = read_progress(run)
    last_activity = None if record is None else record.last_activity_at
    report: dict[str, Any] = {
        # The age, computed here where the clock is. A reader comparing an
        # epoch to its own clock is a reader that can be wrong about the
        # timezone; the age cannot be.
        "last_activity_age_seconds": (
            None if last_activity is None else max(0.0, host.now() - last_activity)
        ),
        "driver_pid": driver_pid,
        "driver_alive": (
            None if driver_pid is None else host.pid_alive(driver_pid)
        ),
        "worker_pid": worker_pid,
        "worker_alive": (
            None if worker_pid is None else host.pid_alive(worker_pid)
        ),
        "progress": record.as_dict() if record is not None else None,
    }
    return report


def _list_entry(
    run_id: str, host: Host
) -> dict[str, Any] | None:
    """Build one listing row for a run id, or `None` on a malformed Run."""
    try:
        run = load_run(run_id)
        attempts = load_attempt_records(run)
    except Exception:  # noqa: BLE001 - a malformed Run must not stop the listing
        return None

    finished = run.result_path.exists()
    running = False if finished else is_in_flight(run.directory, host)
    if finished:
        status = "finished"
    elif running:
        status = "running"
    else:
        status = "abandoned"

    alias = attempts[-1].alias if attempts else None
    return {
        "run_id": run.run_id,
        "role": run.role,
        "alias": alias,
        "status": status,
        "age_seconds": max(0.0, host.now() - run.created),
        "cwd": str(run.cwd),
        "cwd_exists": run.cwd.exists(),
    }


def list_runs(args: argparse.Namespace, host: Host) -> int:
    """List recent Runs, newest first, honouring `--limit` and `--cwd`.

    Show a Run whose `--cwd` no longer exists rather than dropping it. A
    malformed or half-written Run directory is skipped with a note, not
    raised.
    """
    root = runs_root()
    entries: list[dict[str, Any]] = []
    skipped: list[str] = []

    target_cwd: Path | None = args.cwd.resolve() if args.cwd is not None else None

    if root.exists():
        names = sorted(
            (
                candidate.name
                for candidate in root.iterdir()
                if candidate.is_dir() and candidate.name not in _RESERVED_ENTRIES
            ),
            reverse=True,
        )
        for name in names:
            entry = _list_entry(name, host)
            if entry is None:
                skipped.append(name)
                continue
            if target_cwd is not None and Path(entry["cwd"]) != target_cwd:
                continue
            entries.append(entry)
            if len(entries) >= args.limit:
                break

    document = {"runs": entries, "skipped": skipped}
    _print(document, fmt=args.format)
    return EXIT_OK
