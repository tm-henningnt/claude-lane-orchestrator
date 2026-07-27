"""The one seam.

`lane` has exactly four impure needs. Every one is on this port. Everything
else in the package is a pure function over data, so it needs no fake.

The filesystem is deliberately not here. A Run directory is cheap to create,
and a test that asserts on real files is stronger than one that asserts on a
fake.
"""

from __future__ import annotations

import os
import random
import string
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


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


class Host(Protocol):
    """Every impure operation `lane` performs."""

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
