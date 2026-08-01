"""The fake Host, and the fixtures every later test uses.

Because the port is single, one fake serves the whole suite. No test
monkeypatches the process module, touches the network or calls a model.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest

from lane.host import Captured, Streamed

FIXTURES = Path(__file__).parent / "fixtures"


def _as_event_lines(body: str) -> list[str]:
    """Read a recorded transcript as the lines a stream would emit.

    A fixture holding one pretty-printed result document replays as a single
    compact event, so a test written against `--output-format json` still
    describes the same Lane. Anything else replays line by line.
    """
    text = body.strip()
    if not text:
        return []
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        return [line for line in text.splitlines() if line.strip()]
    if isinstance(loaded, dict):
        return [json.dumps(loaded)]
    return [line for line in text.splitlines() if line.strip()]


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
    # A multi-line event stream, per matched command, for the streaming port.
    stream_output: list[tuple[str, str]] = field(default_factory=list)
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

    def on_stream(self, pattern: str, events: str) -> FakeHost:
        """Register a multi-line JSONL body for the streaming port."""
        self.stream_output.append((pattern, events))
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
        """Replay a recorded transcript through the streaming port.

        A response registered with `on` or `on_ok` holds one JSON result
        document, the shape `--output-format json` returned. Replay it as a
        one-event stream so a test written for the old port still describes
        the same Lane. Register a multi-line body with `on_stream` to drive
        the event-by-event path.
        """
        self.captured.append(list(cmd))
        self.captured_env.append(dict(env or {}))
        joined = " ".join(cmd)

        body: str | None = None
        for pattern, text in self.stream_output:
            if pattern in joined:
                body = text
                break
        exit_code = 0
        if body is None:
            for pattern, result in self.responses:
                if pattern in joined:
                    body = result.stdout.strip()
                    exit_code = result.exit_code
                    break
        lines = _as_event_lines(body or "")

        pid = self._next_pid
        self._next_pid += 1
        self.alive_pids.add(pid)
        if on_start is not None:
            on_start(pid)

        events_path.parent.mkdir(parents=True, exist_ok=True)
        seen = 0
        with events_path.open("w", encoding="utf-8") as sink:
            for line in lines:
                try:
                    loaded = json.loads(line)
                except json.JSONDecodeError:
                    loaded = None
                event = loaded if isinstance(loaded, dict) else None
                if event is None or store_event is None or store_event(event):
                    sink.write(line + "\n")
                if event is not None:
                    seen += 1
                    if on_event is not None:
                        on_event(event)
        return Streamed(exit_code, "", pid, seen)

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


def guidance_route(alias: str, provider: str, **overrides: Any) -> dict[str, Any]:
    """One schema-3 Route, stating every field the schema promises.

    Build an inline document with this when a test needs a deterministic offer.
    The real fixture offers every Cost Basis and every width band, so it cannot
    empty a candidate list on one filter alone.
    """
    body: dict[str, Any] = {
        "alias": alias,
        "wide_alias": None,
        "context_tokens": 200_000,
        "available": True,
        "recommendable": True,
        "exhausted": False,
        "cost_basis": "free",
        "entitlement": "per_model",
        "provider_id": provider,
        "offering_id": f"{provider}:{alias}",
        # Since 2026-07-28 Guidance names the credential a draw bills to, in the
        # forms `provider:<id>`, `pool:<name>`, `credential:<VARIABLE>` and
        # `alias:<alias>`. Default to the provider form; a test wanting two
        # credentials behind one provider passes `allowance_id` itself.
        "allowance_id": f"provider:{provider}",
        "fair_use": False,
        # Since 2026-07-29 Guidance states a Reading (`headroom`) and a scale
        # label (`tier`) per Route. Absence is the default: it is the common
        # live case, and it is what proves the `.get` reads work against an
        # older proxy that sends neither field.
        "headroom": None,
        "tier": None,
        "input_usd_per_1m_tokens": 0,
        "output_usd_per_1m_tokens": 0,
        "rate_source": "feed",
        "rate_is_list_price": False,
        "max_output_tokens": 32_768,
        "reason": None,
        "refills_at": None,
    }
    body.update(overrides)
    return body


def guidance_row(
    model: str,
    routes: list[dict[str, Any]],
    *,
    callable_now: bool = True,
    score: float | None = 50.0,
    capabilities: tuple[str, ...] = ("chat", "tool_use"),
) -> dict[str, Any]:
    """One schema-3 row, stating every field the schema promises."""
    return {
        "canonical_model_id": f"vendor-x/{model}",
        "display_name": model,
        "score": score,
        "score_source": "feed" if score is not None else None,
        "scores": {
            "coding": score,
            "reasoning": None,
            "agentic": None,
            "speed": None,
        },
        "capabilities": list(capabilities),
        "callable_now": callable_now,
        "routes": routes,
    }


def guidance_document(
    rows: list[dict[str, Any]], *, axis: str = "coding"
) -> dict[str, Any]:
    """A schema-3 Guidance document holding the given rows."""
    return {
        "schema_version": "3",
        "axis": axis,
        "derived_at": "2026-07-28T00:00:00+00:00",
        "warnings": [],
        "client_advisory": {"removed_last_run": []},
        "rows": rows,
    }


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
