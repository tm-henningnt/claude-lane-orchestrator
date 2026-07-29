"""The command-line entry point's own rules, not the walk behind it.

A dry run answers which Route would serve. It reads no Briefing, so it must
not demand one. Every other Dispatch writes a Run from the Briefing's text,
so the argument stays required there. These tests prove both sides of that
rule at `main`, the entry point `lane` itself calls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lane.cli import EXIT_OK, main
from tests.conftest import FakeHost, fixture_text


@pytest.fixture
def wired_cli(
    tmp_path: Path, config_dir: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeHost, Path]:
    """A config directory and a fake Host answering a guidance call."""
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_LANES_CONFIG_HOME", str(config_dir))
    host.on_ok("guidance", fixture_text("guidance-coding.json"))
    return host, config_dir


def _dispatch_argv(config_dir: Path, *rest: str) -> list[str]:
    return [
        "--roles", str(config_dir / "roles.toml"),
        "--profiles", str(config_dir / "profiles.toml"),
        "dispatch", "--role", "bulk",
        *rest,
    ]


def test_a_dry_run_needs_no_briefing_argument(
    wired_cli: tuple[FakeHost, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dry run reads no Briefing, so it takes none on the command line."""
    host, config_dir = wired_cli

    code = main(_dispatch_argv(config_dir, "--dry-run"), host=host)

    assert code == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert document["status"] in {"dry_run", "no_route"}


def test_a_dispatch_without_a_dry_run_still_requires_the_briefing(
    wired_cli: tuple[FakeHost, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A Dispatch that writes a Run must fail fast with no Briefing.

    argparse gives this message for any other missing required argument.
    `--brief` reports the same way, so a caller does not learn two error
    styles for one kind of mistake.
    """
    host, config_dir = wired_cli

    with pytest.raises(SystemExit) as excinfo:
        main(_dispatch_argv(config_dir), host=host)

    assert excinfo.value.code == 2
    message = capsys.readouterr().err
    assert "--brief" in message
    assert "required" in message


def test_a_dry_run_still_ignores_a_briefing_when_one_is_given(
    wired_cli: tuple[FakeHost, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dry run accepts `--brief` and still reads no file.

    The path need not exist: today's dry run never opens it, and that does
    not change here.
    """
    host, config_dir = wired_cli
    missing_brief = tmp_path / "no-such-briefing.md"
    assert not missing_brief.exists()

    code = main(
        _dispatch_argv(config_dir, "--dry-run", "--brief", str(missing_brief)),
        host=host,
    )

    assert code == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert document["status"] in {"dry_run", "no_route"}
