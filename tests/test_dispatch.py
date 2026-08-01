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

from lane import config, dispatch, guidance, ledger, progress, runs, selection
from lane.config import Role, load_roles, resolve_role
from tests.conftest import (
    FakeHost,
    fixture_json,
    fixture_text,
    guidance_document,
    guidance_route,
    guidance_row,
)

PLAIN_ROLE = Role(name="quick", axis="coding")


def _candidates_from_routes(
    routes: list[dict[str, object]],
) -> list[selection.Candidate]:
    """Build Candidates the way Selection would, from inline Route bodies.

    Every Route lands on its own Allowance unless the body sets a shared
    `allowance_id`, so a caller controls grouping by naming that field.
    """
    answer = guidance.parse_guidance(guidance_document([guidance_row("model-1", routes)]))
    return [selection.build_candidate(route, PLAIN_ROLE) for route in answer.routes]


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
        "allowance": None,
        "exclude_allowance": None,
        "max_concurrency": None,
        "requires_capability": None,
        "allow_fair_use": None,
        "dry_run": False,
        "permission_mode": "bypassPermissions",
        "profile": None,
        "allow_shared_cwd": False,
        "max_attempts": 3,
        "accept_timeout": 30.0,
        "lane_timeout": None,
        "require": None,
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


def _role(config_dir: Path, name: str = "implementer") -> Role:
    return resolve_role(load_roles(config_dir / "roles.toml"), name)


def test_a_successful_dispatch_reports_ok_and_writes_a_result(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    code = dispatch.run_dispatch(args, host, _role(config_dir))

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

    dispatch.run_dispatch(args, host, _role(config_dir))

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

    dispatch.run_dispatch(args, host, _role(config_dir))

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

    dispatch.run_dispatch(args, host, _role(config_dir, "planner"))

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

    dispatch.run_dispatch(args, host, _role(config_dir))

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

    dispatch.run_dispatch(args, host, _role(config_dir))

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

    code = dispatch.run_dispatch(args, host, _role(config_dir))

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
    dispatch.run_dispatch(args, host, _role(config_dir))

    with pytest.raises(runs.ConcurrentRunError, match="allow-shared-cwd"):
        dispatch.run_dispatch(args, host, _role(config_dir))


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

    dispatch.run_dispatch(args, host, _role(config_dir))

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
            models=None,
            max_context=None,
            allowance=None,
            exclude_allowances=None,
            concurrency_caps=None,
            requires_capabilities=None,
            fair_use_allowances=None,
            require=None,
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

    dispatch.run_dispatch(args, host, _role(config_dir))

    run = runs.load_run(json.loads(capsys.readouterr().out)["run_id"])
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    restored = dispatch.DispatchOptions.from_dict(meta["options"])
    assert restored.roles_path == str(args.roles)
    assert restored.profiles_path == str(args.profiles)


# --- the dry run -----------------------------------------------------------


def test_a_dry_run_resolves_the_route_and_launches_nothing(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """It answers which Route would serve, and spends nothing to answer."""
    host, args, _work = wired
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0
    document = json.loads(capsys.readouterr().out)

    assert document["status"] == "dry_run"
    assert document["mode"] == "role"
    assert document["resolved"]["alias"]
    assert document["resolved"]["allowance_source"] == "provider_id"
    assert document["routes_available"] > 0
    assert document["allowances"], "a dry run must say which credentials it maps to"

    assert not host.spawned, "a dry run must launch nothing"
    assert not [cmd for cmd in host.captured if cmd and cmd[0] == "claude"]
    assert not list(runs.runs_root().glob("*")), "a dry run must write no Run"
    assert not ledger.load_ledger(), "a dry run must record no ledger row"


def test_a_dry_run_states_how_much_of_the_failover_order_it_hid(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A truncated list that does not say so reads as the whole order.

    The proxy offered 58 Routes for one ordinary Role on 2026-07-28. A dry run
    that printed them all would cost more context than the Dispatch it
    describes.
    """
    host, args, _work = wired
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))
    document = json.loads(capsys.readouterr().out)

    shown = len(document["failover"])
    assert shown <= dispatch.DRY_RUN_FAILOVER_CAP
    hidden = document.get("failover_not_shown", 0)
    assert 1 + shown + hidden == document["routes_available"]
    assert hidden > 0, "the fixture must offer more Routes than the cap shows"


def test_a_successful_dry_run_reports_every_guidance_warning_in_order(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A stale Reading warns through `warnings`; a successful dry run must not
    drop it. Verified live 2026-07-29: six such warnings were live, one per
    mapped Allowance, while a successful dry run surfaced none of them.
    """
    host, args, _work = wired
    document = fixture_json("guidance-coding.json")
    document["warnings"] = [
        "allowance provider:seat-one headroom is 5.0 hours old, past four"
        " refresh intervals",
        "allowance provider:seat-two headroom is 5.0 hours old, past four"
        " refresh intervals",
    ]
    # `FakeHost` matches the first response registered for a pattern, and
    # `wired` already registered one for "guidance". Put this one first.
    host.on_ok("guidance", json.dumps(document))
    host.responses.insert(0, host.responses.pop())
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["status"] == "dry_run"
    assert result["guidance_warnings"] == document["warnings"]


def test_a_successful_dry_run_reports_an_empty_list_when_guidance_states_none(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`guidance_warnings` is always present, so absence reads as `[]`, not a
    missing key a caller cannot tell from "this build does not report them".
    """
    host, args, _work = wired
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["status"] == "dry_run"
    assert result["guidance_warnings"] == []


def test_a_dry_run_reports_no_route_instead_of_raising(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        dry_run=True,
        allowance="a-provider-nothing-serves",
    )
    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "no_route"
    assert document["no_route"]["filter"] == "allowance"


# --- a Dispatch verifies its required inputs --------------------------------


def test_a_missing_required_input_refuses_before_a_run_exists(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """A Briefing names its files and never carries them, so a sandbox that
    holds none of them produces a Lane that works from its own guesses."""
    host, args, work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        cwd=work,
        require=["inputs/report.md", "inputs/data.csv"],
    )

    with pytest.raises(config.ConfigError) as caught:
        dispatch.run_dispatch(args, host, _role(config_dir))

    message = str(caught.value)
    assert "inputs/report.md" in message
    assert "inputs/data.csv" in message, "every missing path is named, not the first"
    assert not list((runs.runs_root()).glob("2*")), "no Run was written"
    assert ledger.load_ledger() == {}, "no ledger row was written"
    assert not host.captured, "no Lane was launched"


def test_a_present_required_input_permits_the_dispatch(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))
    (work / "inputs").mkdir()
    (work / "inputs" / "report.md").write_text("", encoding="utf-8")
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        cwd=work,
        require=["inputs/report.md"],
    )

    assert dispatch.run_dispatch(args, host, _role(config_dir)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "ok"
    run = runs.load_run(document["run_id"])
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    assert meta["options"]["require"] == ["inputs/report.md"]


def test_an_empty_required_input_still_passes(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """`lane` checks presence, not content. Judging content is the acceptance
    command's job."""
    host, args, work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))
    (work / "empty.md").write_text("", encoding="utf-8")
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), cwd=work, require=["empty.md"]
    )

    assert dispatch.run_dispatch(args, host, _role(config_dir)) == 0


def test_a_dry_run_checks_the_required_inputs_too(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """A dry run is what a caller runs before a fan-out, so it must catch this."""
    host, args, work = wired
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        cwd=work,
        dry_run=True,
        require=["nowhere.md"],
    )

    with pytest.raises(config.ConfigError) as caught:
        dispatch.run_dispatch(args, host, _role(config_dir))

    assert "nowhere.md" in str(caught.value)


# --- the ledger states a terminal state -------------------------------------


def test_a_successful_walk_stamps_the_ledger_finished(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression. The success path never stamped, so a finished Run read
    `running` for ever. Measured 2026-08-01: 35 of 111 rows, none of them
    running."""
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))

    run_id = json.loads(capsys.readouterr().out)["run_id"]
    assert ledger.load_ledger()[run_id].state == ledger.STATE_FINISHED


def test_a_no_route_walk_stamps_the_ledger_finished(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        allowance="a-provider-nothing-serves",
    )

    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "no_route"
    assert ledger.load_ledger()[document["run_id"]].state == ledger.STATE_FINISHED


def test_a_walk_that_faulted_stamps_the_ledger_finished(
    wired: tuple[FakeHost, argparse.Namespace, Path], config_dir: Path
) -> None:
    """A Driver that recorded a fault is finished, not still running."""
    host, args, _work = wired
    run = runs.create_run(
        host,
        role="bulk",
        cwd=args.cwd,
        profile="proxy",
        briefing="do the thing",
        options={"max_attempts": 1},
    )
    ledger.record_run(run, pid=None)

    dispatch._write_failure(run, RuntimeError("the walk broke"))

    assert ledger.load_ledger()[run.run_id].state == ledger.STATE_FINISHED


# --- the model chain, end to end ------------------------------------------


# --- Model mode reports what a Role would have chosen -----------------------


def test_model_mode_reports_the_route_a_role_would_have_picked(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Measured 2026-08-01: 103 of 111 Dispatches used Model mode, so the
    cheapest-first order Guidance publishes was bypassed on 93% of the work,
    and nothing in the output ever said so."""
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    named = [r.alias for r in answer.routes if r.cost_basis == "free"][-1]
    host.on_ok("claude", fixture_text("lane/success.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=named,
    )

    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))

    document = json.loads(capsys.readouterr().out)
    assert document["role_mode_would_choose"]["alias"]
    assert isinstance(document["cheaper_recommendable_routes"], int)


def test_the_comparison_changes_nothing_about_the_route_used(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """It reports. It never re-sorts, refuses or substitutes. ADR 0007."""
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    named = [r.alias for r in answer.routes if r.cost_basis == "free"][-1]
    host.on_ok("claude", fixture_text("lane/success.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=named,
    )

    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))

    capsys.readouterr()
    launched = [
        cmd[cmd.index("--model") + 1]
        for cmd in host.captured
        if cmd and cmd[0] == "claude"
    ]
    assert launched == [named], "the caller named it, so the caller keeps it"


def test_role_mode_states_no_comparison(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Role mode already picked cheapest-first. There is nothing to compare."""
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))

    document = json.loads(capsys.readouterr().out)
    assert "role_mode_would_choose" not in document


def test_an_unstated_cap_covers_the_whole_chain() -> None:
    """No cap was stated, so no cap was intended."""
    assert dispatch.resolve_max_attempts(None, ["a", "b", "c", "d"]) == 4
    assert dispatch.resolve_max_attempts(None, ["a"]) == 3
    assert dispatch.resolve_max_attempts(None, None) == 3


def test_a_stated_cap_is_never_raised() -> None:
    """Capping Attempts is a spend decision. ADR 0006 forbids overriding one."""
    assert dispatch.resolve_max_attempts(1, ["a", "b", "c"]) == 1


def test_a_chain_longer_than_its_cap_is_counted() -> None:
    assert dispatch.unreachable_chain_members(3, 1) == 2
    assert dispatch.unreachable_chain_members(2, 3) == 0


def test_a_dispatch_reports_its_unreachable_chain_members(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Measured 2026-07-31: three Dispatches named a 2-model chain under
    `--max-attempts 1`, and nothing said the fallback was a dead letter."""
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    free = [r.alias for r in answer.routes if r.cost_basis == "free"][:2]
    host.on_ok("claude", fixture_text("lane/success.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=",".join(free),
        max_attempts=1,
    )

    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))

    document = json.loads(capsys.readouterr().out)
    assert document["chain_unreachable"] == 1


def test_a_gone_first_model_does_not_kill_the_chain(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The reported incident, end to end.

    Run `…-ja8po2` named two models, the first was withdrawn, and the Dispatch
    ended `no_route` with the fallback untried. See ADR 0012.
    """
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    served = next(r.alias for r in answer.routes if r.cost_basis == "free")
    host.on_ok("claude", fixture_text("lane/success.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=f"withdrawn-overnight,{served}",
        max_attempts=2,
    )

    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "ok", "the surviving member did the work"
    assert [d["model"] for d in document["chain_dropped"]] == [
        "withdrawn-overnight"
    ]
    assert document["chain_dropped"][0]["filter"] == "model_not_offered"
    tried = [
        cmd[cmd.index("--model") + 1]
        for cmd in host.captured
        if cmd and cmd[0] == "claude"
    ]
    assert tried == [served]


def test_a_barred_model_in_a_chain_still_refuses_the_dispatch(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A Role invariant is never routed around. See ADR 0012."""
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    free = next(r.alias for r in answer.routes if r.cost_basis == "free")
    paid = next(
        (r.alias for r in answer.routes if r.cost_basis == "metered"), None
    )
    assert paid is not None, "the fixture must offer a Route the Role bars"
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=f"{paid},{free}",
        max_attempts=2,
    )

    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "no_route"
    assert document["no_route"]["filter"] == "cost_basis"
    assert not [cmd for cmd in host.captured if cmd and cmd[0] == "claude"], (
        "no Lane was launched"
    )


def test_a_named_chain_advances_on_a_refusal(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
) -> None:
    """Controlling which Allowance drains no longer costs failover.

    Model mode used to dispatch once, so a caller had to choose between naming
    the credential and surviving a refusal. See ADR 0007.
    """
    host, args, work = wired
    answer = guidance.parse_guidance(fixture_json("guidance-coding.json"))
    free = [r.alias for r in answer.routes if r.cost_basis == "free"][:2]
    assert len(free) == 2, "the fixture must offer two free Routes to chain"

    host.on_ok("claude", fixture_text("lane/provider-refusal-quota.json"))
    args = _args(
        args.cwd.parent,
        config_dir,
        Path(args.brief),
        role="bulk",
        cwd=work,
        model=",".join(free),
        max_attempts=2,
    )
    assert dispatch.run_dispatch(args, host, _role(config_dir, "bulk")) == 0

    lane_calls = [cmd for cmd in host.captured if cmd and cmd[0] == "claude"]
    tried = [cmd[cmd.index("--model") + 1] for cmd in lane_calls]
    assert tried == free, (
        "the walk must try each named model in the caller's order"
    )


# --- an Allowance states its distinct Readings ------------------------------


def test_the_rollup_states_the_distinct_set_and_the_count_without_a_reading() -> None:
    """The ticket's own case: four Routes report one share, two report none.

    The rollup must yield the distinct set with one entry and a count of two.
    No key on this Allowance may hold a single summary figure for the share.
    """
    routes = [
        guidance_route(
            f"claude-provider-{n}",
            "provider-a",
            allowance_id="pool:shared",
            headroom={"used_percent": 40.0, "age_seconds": 5.0},
        )
        for n in range(4)
    ] + [
        guidance_route(f"claude-provider-none-{n}", "provider-a", allowance_id="pool:shared")
        for n in range(2)
    ]
    candidates = _candidates_from_routes(routes)

    rollup = dispatch._allowance_rollup(candidates)

    assert len(rollup) == 1
    entry = rollup[0]
    assert entry["headroom_used_percent_seen"] == [40.0]
    assert entry["routes_without_headroom"] == 2
    assert entry["headroom_oldest_age_seconds"] == 5.0
    for forbidden in (
        "headroom_used_percent_min",
        "headroom_used_percent_max",
        "headroom_used_percent_avg",
        "headroom_used_percent",
    ):
        assert forbidden not in entry, f"{forbidden} is a single summary figure"


def test_the_rollup_sorts_and_dedupes_distinct_shares() -> None:
    routes = [
        guidance_route(
            "claude-a",
            "provider-b",
            allowance_id="pool:b",
            headroom={"used_percent": 90.0, "age_seconds": 1.0},
        ),
        guidance_route(
            "claude-b",
            "provider-b",
            allowance_id="pool:b",
            headroom={"used_percent": 10.0, "age_seconds": 30.0},
        ),
        guidance_route(
            "claude-c",
            "provider-b",
            allowance_id="pool:b",
            headroom={"used_percent": 90.0, "age_seconds": 2.0},
        ),
    ]
    candidates = _candidates_from_routes(routes)

    entry = dispatch._allowance_rollup(candidates)[0]

    assert entry["headroom_used_percent_seen"] == [10.0, 90.0]
    assert entry["routes_without_headroom"] == 0
    assert entry["headroom_oldest_age_seconds"] == 30.0


def test_the_rollup_reports_no_reading_when_none_of_its_routes_carry_one() -> None:
    routes = [
        guidance_route("claude-a", "provider-c", allowance_id="pool:c"),
        guidance_route("claude-b", "provider-c", allowance_id="pool:c"),
    ]
    candidates = _candidates_from_routes(routes)

    entry = dispatch._allowance_rollup(candidates)[0]

    assert entry["headroom_used_percent_seen"] == []
    assert entry["routes_without_headroom"] == 2
    assert entry["headroom_oldest_age_seconds"] is None


def test_the_rollup_reads_a_reading_defensively_when_a_subkey_is_absent() -> None:
    """A Reading is an opaque mapping. A missing sub-key must not raise."""
    routes = [
        guidance_route(
            "claude-a",
            "provider-d",
            allowance_id="pool:d",
            headroom={"an_unnamed_future_subkey": "keep-me"},
        ),
    ]
    candidates = _candidates_from_routes(routes)

    entry = dispatch._allowance_rollup(candidates)[0]

    assert entry["headroom_used_percent_seen"] == []
    assert entry["routes_without_headroom"] == 0, (
        "this Route did report a Reading, just not this sub-key"
    )
    assert entry["headroom_oldest_age_seconds"] is None


def test_brief_candidate_carries_headroom_and_tier_like_describe_candidate() -> None:
    """Ticket 02's carried-over criterion: one shape, one code path."""
    routes = [
        guidance_route(
            "claude-a",
            "provider-e",
            allowance_id="pool:e",
            headroom={"used_percent": 12.0},
            tier="<seat-tier>",
        ),
        guidance_route("claude-b", "provider-e", allowance_id="pool:e"),
    ]
    candidates = _candidates_from_routes(routes)

    described = selection.describe_candidate(candidates[0])
    brief = dispatch._brief_candidate(candidates[0])
    assert brief["headroom"] == described["headroom"]
    assert brief["tier"] == described["tier"]

    bare_brief = dispatch._brief_candidate(candidates[1])
    assert bare_brief["headroom"] is None
    assert bare_brief["tier"] is None


def test_brief_candidate_carries_draw_note_and_scale_note_unchanged() -> None:
    """A long note survives despite this function staying compact otherwise."""
    long_note = (
        "Preview: draws 10% of the normal Credits rate. Between 14:00 and "
        "00:00 UTC a stacked discount takes a further 80% off, compounding "
        "to 2% -- 50x the work per Credit. That UTC window is 22:00-08:00 "
        "Beijing time, so it is the afternoon and evening in Europe, never "
        "the night. Preview terms; the vendor may end them without notice. "
        "Padding this out to demonstrate a note beyond 327 characters, so "
        "the same string can double as the long-note regression fixture "
        "used elsewhere in this test module without inventing a second one."
    )
    assert len(long_note) >= 327
    routes = [
        guidance_route(
            "claude-a",
            "provider-e",
            allowance_id="pool:e",
            draw_note=long_note,
            scale_note="Individual/Pro. One quota, no levels.",
        ),
        guidance_route("claude-b", "provider-e", allowance_id="pool:e"),
    ]
    candidates = _candidates_from_routes(routes)

    described = selection.describe_candidate(candidates[0])
    brief = dispatch._brief_candidate(candidates[0])
    assert brief["draw_note"] == described["draw_note"] == long_note
    assert brief["scale_note"] == described["scale_note"]

    bare_brief = dispatch._brief_candidate(candidates[1])
    assert bare_brief["draw_note"] is None
    assert bare_brief["scale_note"] is None


def test_the_dry_run_document_carries_the_notes_advisory(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`notes_advisory` rides beside `headroom_advisory`, and names `scale_note`."""
    host, args, _work = wired
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))
    document = json.loads(capsys.readouterr().out)

    assert document["notes_advisory"] == dispatch.NOTES_ADVISORY
    assert "scale_note" in dispatch.HEADROOM_ADVISORY


def test_the_dry_run_document_carries_the_headroom_advisory(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The advisory rides beside the cap-counts-this-tool-only warning.

    An agent reads the rules without opening a README.
    """
    host, args, _work = wired
    args = _args(
        args.cwd.parent, config_dir, Path(args.brief), role="bulk", dry_run=True
    )
    dispatch.run_dispatch(args, host, _role(config_dir, "bulk"))
    document = json.loads(capsys.readouterr().out)

    assert document["headroom_advisory"] == dispatch.HEADROOM_ADVISORY
    assert "cap_counts_this_tool_only" in document
    assert document["allowances"], "the rollup keys are exercised elsewhere"


# --- a Run in flight states its Progress ------------------------------------


def test_status_reports_the_progress_record_while_a_run_is_in_flight(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The orchestrator hand-rolled a stall watcher because nothing was
    queryable. These are the figures that delete it."""
    from lane.report import report_run

    host, args, _work = wired
    run = runs.create_run(
        host,
        role="bulk",
        cwd=args.cwd,
        profile="proxy",
        briefing="do the thing",
        options={},
    )
    runs.record_driver_pid(run, 4321)
    runs.record_worker_pid(run, 5555)
    host.alive_pids.update({4321, 5555})
    writer = progress.ProgressWriter(run, host, 1, interval=0.0)
    writer.on_event({"type": "assistant"})
    writer.on_event({"type": "assistant"})

    report_run(argparse.Namespace(run_id=run.run_id, format="json"), host)

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "running"
    assert document["driver_alive"] is True
    assert document["worker_alive"] is True
    assert document["progress"]["turns_so_far"] == 2
    assert document["progress"]["last_activity_at"] is not None


def test_status_states_no_progress_once_a_result_exists(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A finished Run has one truth. A stale record must not become a second."""
    from lane.report import report_run

    host, args, _work = wired
    run = runs.create_run(
        host,
        role="bulk",
        cwd=args.cwd,
        profile="proxy",
        briefing="do the thing",
        options={},
    )
    progress.ProgressWriter(run, host, 1, interval=0.0).on_event(
        {"type": "assistant"}
    )
    run.result_path.write_text(
        json.dumps({"run_id": run.run_id, "status": "ok"}), encoding="utf-8"
    )

    report_run(argparse.Namespace(run_id=run.run_id, format="json"), host)

    document = json.loads(capsys.readouterr().out)
    assert document == {"run_id": run.run_id, "status": "ok"}
    assert "progress" not in document


def test_a_walk_clears_the_progress_record_when_the_attempt_ends(
    wired: tuple[FakeHost, argparse.Namespace, Path],
    config_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, args, _work = wired
    host.on_ok("claude -p", fixture_text("lane/success.json"))

    dispatch.run_dispatch(args, host, _role(config_dir))

    run = runs.load_run(json.loads(capsys.readouterr().out)["run_id"])
    assert progress.read_progress(run) is None
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    assert meta["worker_pid"] is None, "the Attempt is over, so the pid is gone"
