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
