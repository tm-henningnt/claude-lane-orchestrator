"""One Dispatch end to end, through the fake Host.

These tests join Selection, the launcher, classification, the Artifact and
the failover walk. A unit test proves one rule; these prove the order the
rules run in.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from lane import dispatch, runs
from tests.conftest import FakeHost, fixture_text


def _args(tmp_path: Path, config_dir: Path, brief: Path, **over: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "roles": config_dir / "roles.toml",
        "profiles": config_dir / "profiles.toml",
        "format": "json",
        "command": "dispatch",
        "role": "implementer",
        "brief": str(brief),
        "cwd": tmp_path / "work",
        "accept": None,
        "wait": True,
        "needs_width": None,
        "min_context": None,
        "axis": None,
        "prefer": None,
        "cost_basis": None,
        "model": None,
        "max_context": None,
        "permission_mode": "bypassPermissions",
        "profile": None,
        "allow_shared_cwd": False,
        "max_attempts": 3,
        "accept_timeout": 30.0,
        "lane_timeout": None,
    }
    base.update(over)
    return argparse.Namespace(**base)


@pytest.fixture
def wired(
    tmp_path: Path, config_dir: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeHost, argparse.Namespace, Path]:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_LANES_CONFIG_HOME", str(config_dir))
    work = tmp_path / "work"
    work.mkdir()
    brief = tmp_path / "brief.md"
    brief.write_text("Do the thing. Report what changed.\n", encoding="utf-8")

    host.on_ok("guidance", fixture_text("guidance-coding.json"))
    host.on_ok("rev-parse HEAD", "abc1234\n")
    host.on_ok("status --porcelain", "")
    return host, _args(tmp_path, config_dir, brief), work


def _role(config_dir: Path, name: str = "implementer") -> object:
    from lane.config import load_roles, resolve_role

    return resolve_role(load_roles(config_dir / "roles.toml"), name)


def test_a_successful_dispatch_reports_ok_and_writes_a_result(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    code = dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "ok"
    assert len(document["attempts"]) == 1
    run = runs.load_run(document["run_id"])
    assert run.result_path.exists()
    assert run.attempt_record_path(1).exists()


def test_a_quota_refusal_with_no_diff_advances_to_the_next_route(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/provider-refusal-quota.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "failed"
    assert len(document["attempts"]) == args.max_attempts, "the walk used its cap"
    aliases = [attempt["alias"] for attempt in document["attempts"]]
    assert len(set(aliases)) == len(aliases), "each Attempt used a different Route"


def test_a_cold_result_makes_exactly_one_attempt(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A Cold Result follows the Dispatch. Advancing would burn Routes."""
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/cold-result.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    document = json.loads(capsys.readouterr().out)
    assert len(document["attempts"]) == 1
    assert document["attempts"][0]["class"] == "cold_result"
    assert document["routes_untried"] > 0


def test_every_attempt_derives_its_own_environment(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """ADR 0005. A later Route can be narrower than an earlier one.

    An Attempt that inherited the first Route's width variables would claim
    a window it never had. This reads the environment each Lane was actually
    given, so it fails if the walk reuses one.
    """
    host, args, _work = wired
    args.role = "planner"
    host.on_ok("claude -p", fixture_text("lane/provider-refusal-quota.json"))

    dispatch.run_dispatch(args, host, _role(config_dir, "planner"))  # type: ignore[arg-type]

    envs = host.lane_envs()
    assert len(envs) >= 2, "the walk made more than one Attempt"
    for env in envs:
        assert ("CLAUDE_CODE_MAX_CONTEXT_TOKENS" in env) == (
            "DISABLE_COMPACT" in env
        ), "the two width variables must move together in every Attempt"
    widths = [env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS") for env in envs]
    aliases = [
        cmd[cmd.index("--model") + 1]
        for cmd in host.captured
        if cmd and cmd[0] == "claude" and "--model" in cmd
    ]
    assert len(set(aliases)) == len(aliases), "each Attempt used its own Alias"
    assert len(widths) == len(envs), "every Attempt derived its own width"


def test_the_briefing_is_recorded_verbatim(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    run = runs.load_run(json.loads(capsys.readouterr().out)["run_id"])
    assert run.briefing_path.read_text(encoding="utf-8") == (
        "Do the thing. Report what changed.\n"
    )


def test_without_an_acceptance_command_the_result_is_unverified(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Silence must never read as green."""
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    document = json.loads(capsys.readouterr().out)
    assert document["verified"] is False
    assert document["accept"] is None


def test_a_detached_dispatch_returns_a_run_id_and_spawns_a_supervisor(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The walk is one code path. A detached Dispatch hands it to a process."""
    host, args, _work = wired
    args.wait = False

    code = dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["run_id"]
    assert document["status"] == "running"
    spawned = host.last_spawn()
    assert "supervise" in spawned.cmd
    assert document["run_id"] in spawned.cmd

    run = runs.load_run(document["run_id"])
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    assert meta["pid"] == spawned_pid(host), "the pid is recorded for liveness"


def spawned_pid(host: FakeHost) -> int:
    return sorted(host.alive_pids)[-1]


def test_a_second_dispatch_in_one_cwd_is_refused(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    host, args, _work = wired
    args.wait = False
    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    with pytest.raises(runs.ConcurrentRunError, match="allow-shared-cwd"):
        dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]


def test_the_options_survive_for_a_supervisor_to_reread(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A detached walk runs in another process, so it rereads the options."""
    host, args, _work = wired
    args.wait = False
    args.accept = "pytest -q"
    args.max_attempts = 2

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    run = runs.load_run(json.loads(capsys.readouterr().out)["run_id"])
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    restored = dispatch.DispatchOptions.from_dict(meta["options"])
    assert restored.accept == "pytest -q"
    assert restored.max_attempts == 2
    assert restored.permission_mode == "bypassPermissions"


def test_a_guidance_fault_reports_instead_of_raising(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression. A fault escaped as a traceback, not as a report.

    The spec promises a clear message naming what stopped the work. `main`
    now catches every fault this tool raises about its own work.
    """
    from lane.cli import EXIT_FAILED, main

    host, args, _work = wired
    host.responses.clear()
    host.on_fail("guidance", exit_code=127, stderr="no such tool")

    code = main(
        [
            "--roles", str(args.roles),
            "--profiles", str(args.profiles),
            "dispatch", "--role", "bulk",
            "--brief", str(args.brief),
            "--cwd", str(args.cwd),
            "--wait",
        ],
        host=host,
    )
    assert code == EXIT_FAILED
    message = capsys.readouterr().err
    assert message.startswith("lane: ")
    assert "litellm-maintainer" in message
    assert "Traceback" not in message


def test_a_supervisor_records_a_fault_instead_of_losing_the_run(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """Regression. Nobody watches a supervisor.

    A fault mid-walk crashed it and wrote no result, so the orchestrator saw
    only an abandoned Run with the reason buried in a log.
    """
    host, args, _work = wired
    run = runs.create_run(
        host,
        role="bulk",
        cwd=args.cwd,
        profile="proxy",
        briefing="do the thing",
        options=dispatch.DispatchOptions(
            accept=None,
            permission_mode="bypassPermissions",
            max_attempts=1,
            accept_timeout=30.0,
            lane_timeout=None,
            axis=None,
            needs_width=None,
            min_context=None,
            prefer=None,
            cost_bases=None,
            model=None,
            max_context=None,
            roles_path=str(args.roles),
            profiles_path=str(args.profiles),
        ).as_dict(),
    )
    host.responses.clear()
    host.on_fail("guidance", exit_code=127, stderr="no such tool")

    code = dispatch.supervise(run.run_id, host)

    assert code != 0
    assert run.result_path.exists(), "the Run must still hold a result"
    document = json.loads(run.result_path.read_text(encoding="utf-8"))
    assert document["status"] == "failed"
    assert "litellm-maintainer" in document["error"]


def test_a_detached_dispatch_records_its_config_paths(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression. A supervisor read the default files, not the given ones.

    So a detached Dispatch resolved its Role against the wrong Role Map.
    """
    host, args, _work = wired
    args.wait = False

    dispatch.run_dispatch(args, host, _role(config_dir))  # type: ignore[arg-type]

    run = runs.load_run(json.loads(capsys.readouterr().out)["run_id"])
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    restored = dispatch.DispatchOptions.from_dict(meta["options"])
    assert restored.roles_path == str(args.roles)
    assert restored.profiles_path == str(args.profiles)
