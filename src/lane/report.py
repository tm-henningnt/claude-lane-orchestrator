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
from lane.runs import UnknownRun, is_in_flight, load_run, runs_root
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
    if isinstance(document, dict) and "runs" in document:
        return _format_list_text(document)
    if isinstance(document, dict):
        return _format_run_text(document)
    return str(document)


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
    for note in document["advice"]:
        lines.append(f"advice: {note}")
    lines.append(f"dir: {document['paths']['dir']}")
    return "\n".join(lines)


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
    _print(document, fmt=args.format)
    return EXIT_OK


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
