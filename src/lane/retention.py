"""Retention: prune a Run only when an operator asks.

Nothing is deleted on success. The Artifact is the evidence of a Dispatch.
A green acceptance can later prove weak, and the Artifact is the record
that shows why. A prune removes that record, so the operator must always
ask for it. `lane prune` never runs on a schedule. It never runs with a
default rule.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from lane.errors import LaneError
from dataclasses import dataclass
from pathlib import Path

from lane import runs
from lane.host import Host

EXIT_OK = 0
EXIT_USAGE = 2

_DURATION_UNITS = {"m": 60.0, "h": 3600.0, "d": 86400.0, "w": 604800.0}
_DURATION_RE = re.compile(r"^(\d+)([mhdw])$")


class RetentionError(LaneError):
    """A prune rule could not be parsed."""


def parse_duration(text: str) -> float:
    """Parse a duration into seconds.

    Accept a positive integer followed by one unit letter: `m` for
    minutes, `h` for hours, `d` for days, or `w` for weeks. For example
    `30m`, `12h`, `7d`, `2w`. Raise `RetentionError` naming the accepted
    forms when the text matches none of them.
    """
    match = _DURATION_RE.match(text.strip())
    if match is None:
        raise RetentionError(
            f"{text!r} is not a duration; use a number followed by"
            " m, h, d or w, for example 30m, 12h, 7d or 2w"
        )
    amount, unit = match.groups()
    return float(amount) * _DURATION_UNITS[unit]


@dataclass(frozen=True)
class PruneRules:
    """The rules a prune applies. At least one must be set.

    `cutoff` selects a Run older than this epoch time. `keep` selects
    every Run except the newest `keep` of them. Set either or both.
    """

    cutoff: float | None = None
    keep: int | None = None


def select_for_removal(
    candidates: list[runs.Run],
    rules: PruneRules,
    *,
    in_flight: set[str],
) -> list[runs.Run]:
    """Choose which Runs a prune removes.

    A Run in flight is never selected, whatever the rules say.

    When both `--older-than` and `--keep` are set, a Run is selected only
    when both rules agree it should go. Either rule alone can name a Run
    the operator still wants; requiring agreement keeps a prune from
    removing more than either rule asked for on its own.

    The order follows the run id, which sorts by time. So the newest `keep`
    Runs are the last entries once sorted.

    `rules.cutoff` is already an absolute time, so this function needs no
    clock.
    """
    assert rules.cutoff is not None or rules.keep is not None, (
        "prune needs a rule: pass --older-than or --keep"
    )
    ordered = sorted(candidates, key=lambda run: run.run_id)

    older_than_ids: set[str] | None = None
    if rules.cutoff is not None:
        older_than_ids = {
            run.run_id for run in ordered if run.created < rules.cutoff
        }

    keep_ids: set[str] | None = None
    if rules.keep is not None:
        cut = max(len(ordered) - rules.keep, 0)
        keep_ids = {run.run_id for run in ordered[:cut]}

    if older_than_ids is not None and keep_ids is not None:
        selected_ids = older_than_ids & keep_ids
    elif older_than_ids is not None:
        selected_ids = older_than_ids
    else:
        assert keep_ids is not None
        selected_ids = keep_ids

    return [
        run
        for run in ordered
        if run.run_id in selected_ids and run.run_id not in in_flight
    ]


def _directory_size(path: Path) -> int:
    total = 0
    for entry in path.rglob("*"):
        if entry.is_file() and not entry.is_symlink():
            total += entry.stat().st_size
    return total


def _prune_stale_symlinks(root: Path, removed_dirs: set[Path]) -> list[Path]:
    """Remove a `latest-by-cwd` symlink whose target is gone.

    Leave a symlink whose target survives untouched.
    """
    link_dir = root / runs.LATEST_BY_CWD_DIR
    if not link_dir.exists():
        return []
    cleaned: list[Path] = []
    for link in sorted(link_dir.iterdir()):
        if not link.is_symlink():
            continue
        target = link.resolve()
        if target in removed_dirs or not target.exists():
            link.unlink()
            cleaned.append(link)
    return cleaned


def prune_runs(args: argparse.Namespace, host: Host) -> int:
    """List, and optionally delete, Runs matching the operator's rule.

    Requires `args.older_than` or `args.keep`; asserts this defensively,
    since `lane.cli` already refuses a bare `prune`. Reports the removed
    Runs and the space freed. Prints JSON by default, text when
    `args.format == "text"`.
    """
    older_than = getattr(args, "older_than", None)
    keep = getattr(args, "keep", None)
    assert older_than is not None or keep is not None, (
        "prune needs a rule: pass --older-than or --keep"
    )

    cutoff: float | None = None
    if older_than is not None:
        try:
            seconds = parse_duration(older_than)
        except RetentionError as exc:
            print(f"lane: {exc}", file=sys.stderr)
            return EXIT_USAGE
        cutoff = host.now() - seconds

    rules = PruneRules(cutoff=cutoff, keep=keep)

    root = runs.runs_root()
    all_runs: list[runs.Run] = []
    in_flight: set[str] = set()
    if root.exists():
        for entry in sorted(root.iterdir()):
            if entry.name == runs.LATEST_BY_CWD_DIR or not entry.is_dir():
                continue
            try:
                run = runs.load_run(entry.name)
            except runs.UnknownRun:
                continue
            all_runs.append(run)
            if runs.is_in_flight(entry, host):
                in_flight.add(entry.name)

    selected = select_for_removal(all_runs, rules, in_flight=in_flight)

    removed: list[str] = []
    freed_bytes = 0
    if not args.dry_run:
        removed_dirs = {run.directory for run in selected}
        for run in selected:
            freed_bytes += _directory_size(run.directory)
            shutil.rmtree(run.directory)
            removed.append(run.run_id)
        _prune_stale_symlinks(root, removed_dirs)
    else:
        for run in selected:
            freed_bytes += _directory_size(run.directory)
            removed.append(run.run_id)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed,
        "freed_bytes": freed_bytes,
    }
    fmt = getattr(args, "format", "json")
    if fmt == "text":
        lines = [
            f"dry_run: {payload['dry_run']}",
            f"removed: {', '.join(removed) if removed else '(none)'}",
            f"freed_bytes: {freed_bytes}",
        ]
        print("\n".join(lines))
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))

    return EXIT_OK
