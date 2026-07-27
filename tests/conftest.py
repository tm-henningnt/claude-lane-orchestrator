"""The fake Host, and the fixtures every later test uses.

Because the port is single, one fake serves the whole suite. No test
monkeypatches the process module, touches the network or calls a model.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pytest

from lane.host import Captured

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class SpawnRecord:
    cmd: list[str]
    env: dict[str, str]
    cwd: Path
    stdin: str
    stdout_path: Path
    stderr_path: Path


@dataclass
class FakeHost:
    """A Host that returns recorded output and records what it was asked."""

    # Match on a substring of the joined command; first match wins.
    responses: list[tuple[str, Captured]] = field(default_factory=list)
    # What a spawned Lane writes to its stdout file, per matched command.
    spawn_output: list[tuple[str, str]] = field(default_factory=list)
    clock: float = 1_800_000_000.0
    suffixes: list[str] = field(default_factory=lambda: ["aaaaaa"])
    alive_pids: set[int] = field(default_factory=set)

    captured: list[list[str]] = field(default_factory=list)
    # The environment of every captured call. Without this a test cannot see
    # what a Lane was actually given, so a width guarantee is unverifiable.
    captured_env: list[dict[str, str]] = field(default_factory=list)
    spawned: list[SpawnRecord] = field(default_factory=list)
    _next_pid: int = 4000
    _suffix_index: int = 0

    def on(self, pattern: str, result: Captured) -> FakeHost:
        self.responses.append((pattern, result))
        return self

    def on_ok(self, pattern: str, stdout: str = "") -> FakeHost:
        return self.on(pattern, Captured(0, stdout, ""))

    def on_fail(
        self, pattern: str, exit_code: int = 1, stderr: str = ""
    ) -> FakeHost:
        return self.on(pattern, Captured(exit_code, "", stderr))

    def on_spawn(self, pattern: str, stdout: str) -> FakeHost:
        self.spawn_output.append((pattern, stdout))
        return self

    def capture(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float | None = None,
    ) -> Captured:
        self.captured.append(list(cmd))
        self.captured_env.append(dict(env or {}))
        joined = " ".join(cmd)
        for pattern, result in self.responses:
            if pattern in joined:
                return result
        return Captured(0, "", "")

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
        self.spawned.append(
            SpawnRecord(list(cmd), dict(env), cwd, stdin, stdout_path, stderr_path)
        )
        joined = " ".join(cmd)
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        body = ""
        for pattern, out in self.spawn_output:
            if pattern in joined:
                body = out
                break
        stdout_path.write_text(body, encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        pid = self._next_pid
        self._next_pid += 1
        self.alive_pids.add(pid)
        return pid

    def now(self) -> float:
        self.clock += 1.0
        return self.clock

    def suffix(self, length: int = 6) -> str:
        value = self.suffixes[self._suffix_index % len(self.suffixes)]
        self._suffix_index += 1
        return value

    def pid_alive(self, pid: int) -> bool:
        return pid in self.alive_pids

    def lane_envs(self) -> list[dict[str, str]]:
        """The environment of every captured `claude` call, in order."""
        return [
            env
            for cmd, env in zip(self.captured, self.captured_env)
            if cmd and cmd[0] == "claude"
        ]

    def last_spawn(self) -> SpawnRecord:
        assert self.spawned, "nothing was spawned"
        return self.spawned[-1]


@pytest.fixture
def host() -> FakeHost:
    return FakeHost()


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> dict[str, object]:
    loaded = json.loads(fixture_text(name))
    assert isinstance(loaded, dict)
    return loaded


@pytest.fixture
def guidance_doc() -> dict[str, object]:
    """A real Guidance document with Aliases redacted.

    Covers wide Routes, middle-band Routes and narrow Routes.
    """
    return fixture_json("guidance-coding.json")


@pytest.fixture
def guidance_json() -> str:
    return fixture_text("guidance-coding.json")


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """A configuration directory holding the two example files."""
    target = tmp_path / "config"
    target.mkdir()
    root = Path(__file__).parent.parent
    shutil.copy(root / "examples" / "roles.toml", target / "roles.toml")
    profiles = target / "profiles.toml"
    profile_path = tmp_path / "profile"
    profile_path.mkdir()
    (profile_path / ".env").write_text(
        'ANTHROPIC_BASE_URL="http://127.0.0.1:4000"\n', encoding="utf-8"
    )
    profiles.write_text(
        f'[profiles.proxy]\npath = "{profile_path}"\n', encoding="utf-8"
    )
    return target


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real git repository with one commit."""
    import subprocess

    work = tmp_path / "repo"
    work.mkdir()
    run: Callable[[list[str]], object] = lambda cmd: subprocess.run(
        cmd, cwd=work, check=True, capture_output=True
    )
    run(["git", "init", "-q", "-b", "main"])
    run(["git", "config", "user.email", "t@example.com"])
    run(["git", "config", "user.name", "Test"])
    (work / "tracked.txt").write_text("one\n", encoding="utf-8")
    run(["git", "add", "-A"])
    run(["git", "commit", "-qm", "seed"])
    return work
