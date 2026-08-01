"""The Run directory and the Baseline.

A Run is the record of one Dispatch, held in one directory outside the
repository. See `CONTEXT.md` for the Run, Attempt, Baseline and Artifact
entries.

This module creates that directory, records the Baseline with read-only git
commands, and guards against a second concurrent Run in one working
directory. It never runs a git command that writes: no add, no commit, no
stash, no checkout, no branch, no worktree. This module does not compute the Artifact
diff. Ticket 08 does that.
"""

from __future__ import annotations

import hashlib
import json
import os
from lane.errors import LaneError
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lane.config import state_home
from lane.host import Host

META_FILE = "meta.json"
BRIEFING_FILE = "briefing.md"
BASELINE_FILE = "baseline.json"
ARTIFACT_FILE = "artifact.diff"
ACCEPT_FILE = "accept.json"
RESULT_FILE = "result.json"

# How long a Run with no recorded pid still counts as in flight. A Lane is
# spawned within a second of the Run being created, so a Run that has no pid
# after this long died before it launched. Without this, such a Run would
# block its working directory for ever.
NO_PID_GRACE_SECONDS = 120.0
LATEST_BY_CWD_DIR = "latest-by-cwd"

# The only git subcommands this module may call. Both are read-only.
READ_ONLY_GIT_SUBCOMMANDS = ("rev-parse", "status")


class RunError(LaneError):
    """A Run could not be created, read or guarded."""


class UnknownRun(RunError):
    """No Run directory exists for the given run id."""


class ConcurrentRunError(RunError):
    """A second Run was refused for a `--cwd` already in flight."""


@dataclass(frozen=True)
class Baseline:
    """The git state recorded before a Lane starts.

    `head` is `None` when `cwd` is not a git repository. `dirty` is the
    sorted list of paths already dirty before launch; the Artifact excludes
    them later.
    """

    is_repo: bool
    head: str | None
    dirty: tuple[str, ...]


@dataclass(frozen=True)
class Run:
    """The record of one Dispatch."""

    run_id: str
    directory: Path
    role: str
    cwd: Path
    profile: str
    created: float

    @property
    def meta_path(self) -> Path:
        return self.directory / META_FILE

    @property
    def briefing_path(self) -> Path:
        return self.directory / BRIEFING_FILE

    @property
    def baseline_path(self) -> Path:
        return self.directory / BASELINE_FILE

    def attempt_record_path(self, n: int) -> Path:
        """Where this tool records its own view of an Attempt.

        Kept apart from `attempt_json_path`, which holds the Lane's own
        output verbatim. One file per writer keeps both readable.
        """
        return self.directory / f"attempt-{n:02d}.record.json"

    def attempt_events_path(self, n: int) -> Path:
        """Where one Attempt's event stream lands, one JSON object per line.

        A Run written before ADR 0011 holds `attempt-NN.json` instead: one
        whole result document. Both are read.
        """
        return self.directory / f"attempt-{n:02d}.jsonl"

    def attempt_json_path(self, n: int) -> Path:
        return self.directory / f"attempt-{n:02d}.json"

    def attempt_log_path(self, n: int) -> Path:
        return self.directory / f"attempt-{n:02d}.log"

    @property
    def artifact_path(self) -> Path:
        return self.directory / ARTIFACT_FILE

    @property
    def accept_path(self) -> Path:
        return self.directory / ACCEPT_FILE

    @property
    def result_path(self) -> Path:
        return self.directory / RESULT_FILE


def runs_root(state_root: Path | None = None) -> Path:
    """Where every Run directory lives."""
    return (state_root or state_home()) / "runs"


def build_run_id(host: Host) -> str:
    """Build a run id from a sortable timestamp and a short suffix.

    The id sorts by time and holds no secret. It never contains Briefing
    text.
    """
    stamp = datetime.fromtimestamp(host.now(), tz=timezone.utc)
    timestamp = stamp.strftime("%Y%m%dT%H%M%S%f")
    return f"{timestamp}-{host.suffix()}"


def _cwd_hash(cwd: Path) -> str:
    resolved = str(cwd.resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def _read_meta(run_dir: Path) -> dict[str, Any]:
    with (run_dir / META_FILE).open("r", encoding="utf-8") as handle:
        loaded = json.loads(handle.read())
    assert isinstance(loaded, dict)
    return loaded


def _update_meta(run: Run, changes: dict[str, Any]) -> None:
    """Merge keys into a Run's `meta.json`, in place."""
    body = json.loads(run.meta_path.read_text(encoding="utf-8"))
    body.update(changes)
    run.meta_path.write_text(
        json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def record_driver_pid(run: Run, pid: int) -> None:
    """Record the pid of the process running this Run's Attempt walk.

    A Dispatch that waits is its own Driver. A detached one spawns a second
    process to be one. Both record here, because `is_in_flight` and the concurrency
    guard must answer the same way for either. Before this only the detached
    path recorded, so a working foreground Run read as dead after the grace
    period and the guard let a second Lane into the same tree.

    `pid` is written too, with the same value, so a Run directory this build
    writes still reads on an older one.
    """
    _update_meta(run, {"driver_pid": pid, "pid": pid})


def record_worker_pid(run: Run, pid: int | None) -> None:
    """Record the pid of the Lane itself, or clear it when the Attempt ends.

    This is not the Driver. A caller asking "is the worker alive" was asking a
    question nothing could answer, because the Lane's own pid was never kept.
    """
    _update_meta(run, {"worker_pid": pid})


def read_meta_pids(run_dir: Path) -> dict[str, int | None]:
    """The Driver and worker pids a Run recorded, either or both `None`."""
    meta = _read_meta(run_dir)
    driver = meta.get("driver_pid", meta.get("pid"))
    worker = meta.get("worker_pid")
    return {
        "driver_pid": driver if isinstance(driver, int) else None,
        "worker_pid": worker if isinstance(worker, int) else None,
    }


def is_in_flight(run_dir: Path, host: Host) -> bool:
    """Whether a Run directory names a Dispatch still running.

    A Run that already wrote `result.json` is finished. A Run with a recorded
    Driver pid is in flight only while that pid is alive.

    A Run with no recorded Driver is in flight only inside a grace period. The
    gap between creating a Run and starting its Driver is short. A Run that
    fails inside that gap would otherwise block its working directory for
    ever, because no pid can ever prove it dead.

    Read `driver_pid`, falling back to `pid` for a Run directory written
    before the two were distinguished.
    """
    if (run_dir / RESULT_FILE).exists():
        return False
    meta = _read_meta(run_dir)
    pid = meta.get("driver_pid", meta.get("pid"))
    if pid is None:
        created = meta.get("created")
        if not isinstance(created, (int, float)):
            return False
        return host.now() - float(created) < NO_PID_GRACE_SECONDS
    assert isinstance(pid, int)
    return host.pid_alive(pid)


def in_flight_runs_for_cwd(
    host: Host, cwd: Path, *, state_root: Path | None = None
) -> list[Path]:
    """List Run directories in flight for one `--cwd`.

    Ticket 10's ledger reuses this to report Runs in flight as advice.
    """
    root = runs_root(state_root)
    if not root.exists():
        return []
    resolved = str(cwd.resolve())
    in_flight: list[Path] = []
    for candidate in sorted(root.iterdir()):
        if candidate.name == LATEST_BY_CWD_DIR or not candidate.is_dir():
            continue
        meta_path = candidate / META_FILE
        if not meta_path.exists():
            continue
        meta = _read_meta(candidate)
        if meta.get("cwd") != resolved:
            continue
        if is_in_flight(candidate, host):
            in_flight.append(candidate)
    return in_flight


def guard_concurrency(
    host: Host,
    cwd: Path,
    *,
    allow_shared_cwd: bool,
    state_root: Path | None = None,
) -> None:
    """Refuse a second concurrent Run in one `--cwd`.

    Two Lanes in one tree make the Artifact unattributable. Pass
    `allow_shared_cwd=True` to permit it anyway.
    """
    if allow_shared_cwd:
        return
    in_flight = in_flight_runs_for_cwd(host, cwd, state_root=state_root)
    if in_flight:
        names = ", ".join(sorted(p.name for p in in_flight))
        raise ConcurrentRunError(
            f"a Run is already in flight for {cwd}: {names};"
            f" pass --allow-shared-cwd to permit a second Run"
        )


def _update_latest_by_cwd(run: Run, *, state_root: Path | None = None) -> None:
    """Point `runs/latest-by-cwd/<hash>` at the newest Run for a path.

    Replace the symlink through a temporary name and `os.replace`, so a
    repeated dispatch never fails on an existing link.
    """
    link_dir = runs_root(state_root) / LATEST_BY_CWD_DIR
    link_dir.mkdir(parents=True, exist_ok=True)
    link_path = link_dir / _cwd_hash(run.cwd)
    temp_path = link_dir / f".{link_path.name}.tmp-{run.run_id}"
    temp_path.symlink_to(run.directory)
    os.replace(temp_path, link_path)


def record_baseline(host: Host, cwd: Path) -> Baseline:
    """Record HEAD and the already-dirty files, read-only.

    Use `git rev-parse HEAD` and `git status --porcelain`. Never run a git
    command that writes. Handle a `cwd` that is not a git repository by
    recording `is_repo=False` and continuing without raising.
    """
    head_result = host.capture(["git", "rev-parse", "HEAD"], cwd=cwd)
    if not head_result.ok:
        return Baseline(is_repo=False, head=None, dirty=())
    head = head_result.stdout.strip()

    status_result = host.capture(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"], cwd=cwd
    )
    dirty: list[str] = []
    for line in status_result.stdout.splitlines():
        if not line.strip():
            continue
        # Porcelain v1: two status letters, a space, then the path. A
        # rename line reads "old -> new"; keep the new path.
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        dirty.append(path)

    return Baseline(is_repo=True, head=head, dirty=tuple(sorted(dirty)))


def create_run(
    host: Host,
    *,
    role: str,
    cwd: Path,
    profile: str,
    briefing: str,
    options: dict[str, Any],
    allow_shared_cwd: bool = False,
    state_root: Path | None = None,
) -> Run:
    """Create a Run directory, write its meta and Briefing, and guard it.

    Refuse a second concurrent Run in `cwd` unless `allow_shared_cwd` is
    set. Write `meta.json` and `briefing.md`, then point
    `latest-by-cwd/<hash>` at the new Run.
    """
    guard_concurrency(
        host, cwd, allow_shared_cwd=allow_shared_cwd, state_root=state_root
    )

    run_id = build_run_id(host)
    created = host.now()
    directory = runs_root(state_root) / run_id
    directory.mkdir(parents=True)

    run = Run(
        run_id=run_id,
        directory=directory,
        role=role,
        cwd=cwd,
        profile=profile,
        created=created,
    )

    meta = {
        "run_id": run_id,
        "role": role,
        "cwd": str(cwd.resolve()),
        "profile": profile,
        "options": options,
        "created": created,
        "pid": None,
    }
    run.meta_path.write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    run.briefing_path.write_text(briefing, encoding="utf-8")

    baseline = record_baseline(host, cwd)
    run.baseline_path.write_text(
        json.dumps(
            {
                "is_repo": baseline.is_repo,
                "head": baseline.head,
                "dirty": list(baseline.dirty),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    _update_latest_by_cwd(run, state_root=state_root)

    return run


def load_run(run_id: str, *, state_root: Path | None = None) -> Run:
    """Load a Run from disk by id.

    Raise `UnknownRun` when no directory or `meta.json` exists for it.
    """
    directory = runs_root(state_root) / run_id
    meta_path = directory / META_FILE
    if not meta_path.exists():
        raise UnknownRun(f"no Run recorded for run id {run_id!r}")
    meta = _read_meta(directory)
    return Run(
        run_id=run_id,
        directory=directory,
        role=str(meta["role"]),
        cwd=Path(str(meta["cwd"])),
        profile=str(meta["profile"]),
        created=float(meta["created"]),
    )
