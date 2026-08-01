"""The seam itself.

These tests guard the design rule every later ticket inherits: the Host
carries four operations, and nothing else in the package performs an impure
act.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from lane.host import Captured, RealHost
from tests.conftest import FakeHost

SOURCE = Path(__file__).parent.parent / "src" / "lane"

# Only the port may reach these. Anything else must take a Host.
FORBIDDEN_IMPORTS = {"subprocess", "random", "time"}
PORT_MODULE = "host.py"


def test_only_the_port_performs_impure_acts() -> None:
    offenders: list[str] = []
    for module in sorted(SOURCE.glob("*.py")):
        if module.name == PORT_MODULE:
            continue
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if name in FORBIDDEN_IMPORTS:
                    offenders.append(f"{module.name} imports {name}")
    assert not offenders, (
        "these modules bypass the Host port: " + "; ".join(offenders)
    )


def test_the_fake_records_what_it_was_asked(host: FakeHost) -> None:
    host.on_ok("guidance", '{"ok": true}')
    result = host.capture(["litellm-maintainer", "guidance", "--json"])
    assert result.ok and result.stdout == '{"ok": true}'
    assert host.captured == [["litellm-maintainer", "guidance", "--json"]]


def test_the_fake_is_deterministic(host: FakeHost) -> None:
    host.suffixes = ["abc123", "def456"]
    assert (host.suffix(), host.suffix(), host.suffix()) == (
        "abc123",
        "def456",
        "abc123",
    )
    assert host.now() < host.now()


def test_the_fake_writes_a_spawned_lane_output(
    host: FakeHost, tmp_path: Path
) -> None:
    host.on_spawn("claude", '{"is_error": false}')
    pid = host.spawn_detached(
        ["claude", "-p"],
        env={},
        cwd=tmp_path,
        stdin="brief",
        stdout_path=tmp_path / "out.json",
        stderr_path=tmp_path / "err.log",
    )
    assert host.pid_alive(pid)
    assert (tmp_path / "out.json").read_text() == '{"is_error": false}'
    assert host.last_spawn().stdin == "brief"


def test_the_real_host_reports_a_missing_command() -> None:
    result = RealHost().capture(["definitely-not-a-real-binary-xyz"])
    assert result.exit_code == 127
    assert not result.ok


def test_the_real_host_captures_output() -> None:
    result = RealHost().capture(["printf", "hello"])
    assert result == Captured(0, "hello", "")


def test_the_real_host_passes_stdin() -> None:
    result = RealHost().capture(["cat"], stdin="from stdin")
    assert result.stdout == "from stdin"


def test_the_real_host_reports_a_timeout() -> None:
    result = RealHost().capture(["sleep", "5"], timeout=0.2)
    assert result.exit_code == 124


@pytest.mark.parametrize("pid", [999_999_999])
def test_the_real_host_sees_a_dead_pid(pid: int) -> None:
    assert RealHost().pid_alive(pid) is False


# --- the streaming port, against real processes ------------------------------


def test_the_stream_writes_each_line_as_it_arrives(tmp_path: Path) -> None:
    """ADR 0011. Nothing may be buffered until the child exits."""
    events = tmp_path / "attempt-01.jsonl"
    seen: list[str] = []

    result = RealHost().stream(
        ["printf", '{"type": "system"}\n{"type": "result"}\n'],
        events_path=events,
        on_event=lambda event: seen.append(str(event.get("type"))),
    )

    assert result.exit_code == 0
    assert result.events_seen == 2
    assert seen == ["system", "result"]
    assert events.read_text(encoding="utf-8").count("\n") == 2


def test_the_stream_reports_the_childs_pid_before_it_finishes(
    tmp_path: Path,
) -> None:
    started: list[int] = []

    RealHost().stream(
        ["printf", '{"type": "result"}\n'],
        events_path=tmp_path / "events.jsonl",
        on_start=started.append,
    )

    assert started and started[0] > 0


def test_a_silent_child_still_hits_its_timeout(tmp_path: Path) -> None:
    """Regression. The read loop blocks on the pipe.

    A deadline checked inside the loop only fires when the next line arrives,
    so a Lane that hangs before writing anything would never be killed. The
    clock runs on its own thread for that reason.
    """
    result = RealHost().stream(
        ["sleep", "30"],
        events_path=tmp_path / "events.jsonl",
        timeout=0.5,
    )

    assert result.exit_code == 124, "a timeout reports 124, as `capture` does"


def test_a_line_that_is_not_json_is_stored_and_never_dispatched(
    tmp_path: Path,
) -> None:
    """A broken stream is evidence. Keep it, and let the caller judge it."""
    events = tmp_path / "events.jsonl"
    seen: list[dict[str, object]] = []

    result = RealHost().stream(
        ["printf", 'not json at all\n{"type": "result"}\n'],
        events_path=events,
        on_event=seen.append,
    )

    assert result.events_seen == 1
    assert len(seen) == 1
    assert "not json at all" in events.read_text(encoding="utf-8")


def test_an_unstored_event_still_reaches_the_caller(tmp_path: Path) -> None:
    """A chunk event advances the Progress Record and is never kept."""
    events = tmp_path / "events.jsonl"
    seen: list[str] = []

    RealHost().stream(
        ["printf", '{"type": "stream_event"}\n{"type": "result"}\n'],
        events_path=events,
        on_event=lambda event: seen.append(str(event.get("type"))),
        store_event=lambda event: event.get("type") != "stream_event",
    )

    assert seen == ["stream_event", "result"]
    body = events.read_text(encoding="utf-8")
    assert "stream_event" not in body
    assert "result" in body


def test_a_missing_binary_reports_rather_than_raises(tmp_path: Path) -> None:
    result = RealHost().stream(
        ["definitely-not-a-real-binary-xyz"],
        events_path=tmp_path / "events.jsonl",
    )

    assert result.exit_code == 127
    assert result.pid is None


def test_a_large_briefing_does_not_deadlock_the_stream(tmp_path: Path) -> None:
    """Regression. Three pipes, and every one can fill.

    Writing the Briefing inline blocked once stdin's buffer filled, while the
    child blocked writing output nobody was reading yet. A pipe buffer is
    about 64 KiB, so a Briefing above that hung for ever.
    """
    briefing = "x" * 400_000
    # The child writes a large stdout BEFORE it reads stdin. Under the old
    # code the parent was still writing the Briefing, so nothing drained
    # stdout, the child blocked, and it never reached the read. Both sides
    # waited for the other.
    noise = "z" * 300_000

    result = RealHost().stream(
        ["sh", "-c", f'printf "%s" "{noise}"; cat > /dev/null; printf \'\n{{"type": "result"}}\n\''],
        stdin=briefing,
        events_path=tmp_path / "events.jsonl",
        timeout=30.0,
    )

    assert result.exit_code == 0, "a large Briefing must not hang the Lane"
    assert result.events_seen == 1


def test_a_chatty_stderr_does_not_deadlock_the_stream(tmp_path: Path) -> None:
    """Regression. stderr was drained only after stdout reached EOF.

    A Lane that filled its stderr buffer blocked before it could finish
    writing stdout, so neither pipe ever moved again.
    """
    noise = "y" * 300_000

    result = RealHost().stream(
        ["sh", "-c", f'printf "%s" "{noise}" >&2; printf \'{{"type": "result"}}\n\''],
        events_path=tmp_path / "events.jsonl",
        timeout=30.0,
    )

    assert result.exit_code == 0, "a chatty Lane must not hang"
    assert len(result.stderr) >= 300_000, "its stderr is kept whole"
