"""What a Run states about an Attempt still in flight.

A Progress Record is derived and disposable. It is never evidence: the
Artifact is, and the Result document is. A reader ignores this file the
moment `result.json` exists, so a finished Run has one truth and not two.

Warning: nothing here rules on the figures. `lane` states the turn count and
the time of the last event, and whether a silent Lane is stalled or thinking
is the caller's judgement. This is the rule ADR 0009 set for a Reading,
applied to the same shape of claim: a tool that cannot tell a wedged Lane
from a model reading a large diff must not pretend it can. So no `stalled`
field, no threshold, and no word like `healthy` in any output.

This module writes one small JSON file and reads the clock through the Host.
It never launches anything.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lane.host import Host
from lane.runs import Run

PROGRESS_FILE = "progress.json"

# How often the record may reach disk. A chunk event arrives many times a
# second, and a write per chunk would spend a Run's wall clock on the
# filesystem. The figures advance in memory either way; only the write waits.
WRITE_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class Progress:
    """The figures one Attempt has reached so far."""

    attempt: int
    attempt_started_at: float
    turns_so_far: int = 0
    last_activity_at: float | None = None
    last_event_kind: str | None = None
    output_tokens_seen: int = 0
    worker_pid: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "attempt_started_at": self.attempt_started_at,
            "turns_so_far": self.turns_so_far,
            "last_activity_at": self.last_activity_at,
            "last_event_kind": self.last_event_kind,
            "output_tokens_seen": self.output_tokens_seen,
            "worker_pid": self.worker_pid,
        }

    @staticmethod
    def from_dict(body: dict[str, Any]) -> "Progress":
        return Progress(
            attempt=int(body.get("attempt", 0)),
            attempt_started_at=float(body.get("attempt_started_at", 0.0)),
            turns_so_far=int(body.get("turns_so_far", 0)),
            last_activity_at=(
                None
                if body.get("last_activity_at") is None
                else float(body["last_activity_at"])
            ),
            last_event_kind=(
                None
                if body.get("last_event_kind") is None
                else str(body["last_event_kind"])
            ),
            output_tokens_seen=int(body.get("output_tokens_seen", 0)),
            worker_pid=(
                None if body.get("worker_pid") is None else int(body["worker_pid"])
            ),
        )


def progress_path(run: Run) -> Path:
    return run.directory / PROGRESS_FILE


def read_progress(run: Run) -> Progress | None:
    """Read the Progress Record, or None when there is none or it is broken.

    A half-written record is not an error. It is a Run that is moving.
    """
    path = progress_path(run)
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(body, dict):
        return None
    return Progress.from_dict(body)


def clear_progress(run: Run) -> None:
    """Remove the Progress Record. A finished Run states its Result instead."""
    progress_path(run).unlink(missing_ok=True)


def advance(progress: Progress, event: dict[str, Any], now: float) -> Progress:
    """Fold one stream event into the record.

    A turn is one assistant message. A chunk event carries no turn but does
    carry the fact that the Lane is alive, which is the whole reason chunk
    events are consumed at all: without them a Lane thinking for six minutes
    on one turn looks the same as a Lane that died.
    """
    kind = str(event.get("type") or "unknown")
    turns = progress.turns_so_far + (1 if kind == "assistant" else 0)
    tokens = progress.output_tokens_seen + _output_tokens(event)
    return replace(
        progress,
        turns_so_far=turns,
        last_activity_at=now,
        last_event_kind=kind,
        output_tokens_seen=tokens,
    )


def _output_tokens(event: dict[str, Any]) -> int:
    """Output tokens this event reports, or 0.

    Read defensively. A stream event is the harness's shape, not ours, and a
    key this build does not know must never raise inside a running Lane.
    """
    message = event.get("message")
    if not isinstance(message, dict):
        return 0
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return 0
    tokens = usage.get("output_tokens")
    return tokens if isinstance(tokens, int) else 0


class ProgressWriter:
    """Advance a Progress Record and write it, at most once an interval.

    Hold one of these per Attempt. Call `on_event` from the stream and
    `finish` when the Attempt ends.
    """

    def __init__(
        self,
        run: Run,
        host: Host,
        attempt: int,
        *,
        interval: float = WRITE_INTERVAL_SECONDS,
    ) -> None:
        self._run = run
        self._host = host
        self._interval = interval
        self._progress = Progress(attempt=attempt, attempt_started_at=host.now())
        self._last_write = 0.0
        self._write()

    @property
    def progress(self) -> Progress:
        return self._progress

    def on_start(self, pid: int) -> None:
        """Record the Lane's own pid, as soon as it exists."""
        self._progress = replace(self._progress, worker_pid=pid)
        self._write()

    def on_event(self, event: dict[str, Any]) -> None:
        now = self._host.now()
        self._progress = advance(self._progress, event, now)
        if now - self._last_write >= self._interval:
            self._write()

    def finish(self) -> None:
        """Clear the record. The Attempt is over, so it states nothing."""
        clear_progress(self._run)

    def _write(self) -> None:
        progress_path(self._run).write_text(
            json.dumps(self._progress.as_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._last_write = self._progress.last_activity_at or self._host.now()
