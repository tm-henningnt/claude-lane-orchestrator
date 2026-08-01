"""The one seam.

`lane` has exactly four impure needs. Every one is on this port. Everything
else in the package is a pure function over data, so it needs no fake.

The filesystem is deliberately not here. A Run directory is cheap to create,
and a test that asserts on real files is stronger than one that asserts on a
fake.
"""

from __future__ import annotations

import json
import os
import random
import string
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol


def _as_text(value: str | bytes | None) -> str:
    """Read captured output as text, whatever form it arrives in."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


@dataclass(frozen=True)
class Captured:
    """The result of running a command to completion."""

    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


@dataclass(frozen=True)
class Streamed:
    """The result of running a command whose output was streamed to disk.

    Holds no transcript. The events are on disk, one JSON object per line, at
    the path the caller named. `stderr` is small and stays in memory.
    """

    exit_code: int
    stderr: str
    # The Lane's own pid, for as long as it ran. `None` when the process never
    # started.
    pid: int | None
    events_seen: int


class Host(Protocol):
    """Every impure operation `lane` performs."""

    def stream(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float | None = None,
        events_path: Path,
        on_event: "Callable[[dict[str, Any]], None] | None" = None,
        on_start: "Callable[[int], None] | None" = None,
        store_event: "Callable[[dict[str, Any]], bool] | None" = None,
    ) -> Streamed:
        """Run a command, writing each line of its stdout to `events_path`.

        Call `on_start` with the child's pid as soon as it exists, and
        `on_event` per parsed JSON line. Never buffer the whole stream: the
        point of this port is that a Run in flight has something to state.

        `store_event` decides what reaches disk. Every event reaches
        `on_event` either way, so a caller can consume an event it does not
        want to keep. Without it, everything is stored.

        A line that is not a JSON object is always stored and never passed to
        `on_event`. The caller decides what an unreadable stream means.
        """
        ...

    def capture(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float | None = None,
    ) -> Captured:
        """Run a command to completion and capture its output."""
        ...

    def spawn_detached(
        self,
        cmd: list[str],
        *,
        env: dict[str, str],
        cwd: Path,
        stdin: str,
        stdout_path: Path,
        stderr_path: Path,
    ) -> int:
        """Start a process, stream its output to files, and return its pid."""
        ...

    def now(self) -> float:
        """Seconds since the epoch."""
        ...

    def suffix(self, length: int = 6) -> str:
        """A short random string for a run id."""
        ...

    def pid_alive(self, pid: int) -> bool:
        """Whether a process this Host spawned is still running."""
        ...


class RealHost:
    """The production Host."""

    def stream(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float | None = None,
        events_path: Path,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_start: Callable[[int], None] | None = None,
        store_event: Callable[[dict[str, Any]], bool] | None = None,
    ) -> Streamed:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            child = subprocess.Popen(
                cmd,
                env=env,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError as exc:
            return Streamed(127, str(exc), None, 0)

        if on_start is not None:
            on_start(child.pid)

        # Warning: the read loop below blocks on the pipe, so a deadline
        # checked inside it only fires when the next line arrives. A Lane that
        # hangs before it writes anything would never be killed. So the clock
        # runs on its own thread, which is the one place a timeout can be
        # honoured whether the Lane is silent or noisy.
        killed = threading.Event()

        def _kill_on_deadline() -> None:
            killed.set()
            child.kill()

        watchdog = (
            None if timeout is None else threading.Timer(timeout, _kill_on_deadline)
        )
        if watchdog is not None:
            watchdog.daemon = True
            watchdog.start()

        seen = 0
        assert child.stdin is not None and child.stdout is not None

        # Warning: three pipes, and every one can fill. Writing the Briefing
        # inline would block once stdin's buffer filled, while the Lane blocked
        # writing output nobody was reading yet. Draining stderr only after
        # stdout closed would deadlock the same way on a chatty Lane. A
        # Briefing names its files rather than carrying them, so it is usually
        # small — but "usually" is not a guarantee, and the failure is a hang.
        # So stdin and stderr each get their own thread, and this one reads
        # stdout.
        def _feed_stdin() -> None:
            assert child.stdin is not None
            try:
                if stdin is not None:
                    child.stdin.write(stdin)
                child.stdin.close()
            except (BrokenPipeError, ValueError, OSError):
                # The Lane died before it read the Briefing. Its exit code and
                # its stderr say why; nothing is recoverable here.
                pass

        stderr_chunks: list[str] = []

        def _drain_stderr() -> None:
            if child.stderr is None:
                return
            try:
                stderr_chunks.append(child.stderr.read())
            except (ValueError, OSError):
                pass

        writer = threading.Thread(target=_feed_stdin, daemon=True)
        draining = threading.Thread(target=_drain_stderr, daemon=True)
        writer.start()
        draining.start()

        # Flush per line. A reader tailing this file is the whole point, and a
        # buffered write would hold a Run's evidence in memory until it exits,
        # which is the defect this port exists to remove.
        with events_path.open("w", encoding="utf-8") as sink:
            for line in child.stdout:
                text = line.strip()
                event: dict[str, Any] | None = None
                if text:
                    try:
                        loaded = json.loads(text)
                    except json.JSONDecodeError:
                        loaded = None
                    if isinstance(loaded, dict):
                        event = loaded
                if event is None or store_event is None or store_event(event):
                    sink.write(line)
                    sink.flush()
                if event is not None:
                    seen += 1
                    if on_event is not None:
                        on_event(event)

        child.wait()
        if watchdog is not None:
            watchdog.cancel()
        timed_out = killed.is_set()

        writer.join(timeout=5.0)
        draining.join(timeout=5.0)
        stderr = _as_text("".join(stderr_chunks))
        if child.stderr is not None:
            child.stderr.close()
        # 124 is what `capture` reports for a timeout, and `classify` reads
        # that number. One meaning, one number, whichever port ran the Lane.
        exit_code = 124 if timed_out else (child.returncode or 0)
        return Streamed(exit_code, stderr or ("timed out" if timed_out else ""), child.pid, seen)

    def capture(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float | None = None,
    ) -> Captured:
        try:
            done = subprocess.run(
                cmd,
                env=env,
                cwd=cwd,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            return Captured(127, "", str(exc))
        except subprocess.TimeoutExpired as exc:
            # A timeout can carry bytes even in text mode. Decode either form.
            return Captured(124, _as_text(exc.stdout), _as_text(exc.stderr) or "timed out")
        return Captured(done.returncode, done.stdout, done.stderr)

    def spawn_detached(
        self,
        cmd: list[str],
        *,
        env: dict[str, str],
        cwd: Path,
        stdin: str,
        stdout_path: Path,
        stderr_path: Path,
    ) -> int:
        stdin_path = stdout_path.parent / "stdin.txt"
        stdin_path.write_text(stdin, encoding="utf-8")
        with (
            stdin_path.open("r", encoding="utf-8") as fin,
            stdout_path.open("w", encoding="utf-8") as fout,
            stderr_path.open("w", encoding="utf-8") as ferr,
        ):
            child = subprocess.Popen(
                cmd,
                env=env,
                cwd=cwd,
                stdin=fin,
                stdout=fout,
                stderr=ferr,
                start_new_session=True,
            )
        return child.pid

    def now(self) -> float:
        return time.time()

    def suffix(self, length: int = 6) -> str:
        alphabet = string.ascii_lowercase + string.digits
        return "".join(random.choices(alphabet, k=length))

    def pid_alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
