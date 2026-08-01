"""The Run directory and the Baseline.

Tests use the `repo` fixture for a real working directory and `tmp_path`
for the state directory. The Host is the fake from `conftest.py`, so a git
command's output is stubbed on it rather than produced by a real `git`
process — the point of the seam is that this module never shells out on
its own.

Two tests use the real Host on purpose. A stub proves the plumbing and not
the parsing, so the porcelain parser is checked against real `git` output.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lane import runs
from tests.conftest import FakeHost

READ_ONLY_GIT_SUBCOMMANDS = ("rev-parse", "status")


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "state"
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(target))
    return target


def _stub_clean_repo(host: FakeHost, sha: str = "a" * 40) -> None:
    host.on_ok("rev-parse HEAD", f"{sha}\n")
    host.on_ok("status --porcelain", "")


def _stub_dirty_repo(host: FakeHost, sha: str = "b" * 40) -> None:
    host.on_ok("rev-parse HEAD", f"{sha}\n")
    host.on_ok(
        "status --porcelain",
        " M dirty.txt\n?? new.txt\n",
    )


def _stub_non_repo(host: FakeHost) -> None:
    host.on_fail("rev-parse HEAD", exit_code=128, stderr="not a git repository")


def _create(host: FakeHost, cwd: Path, **overrides: object) -> runs.Run:
    kwargs: dict[str, object] = {
        "role": "reviewer",
        "cwd": cwd,
        "profile": "proxy",
        "briefing": "Review the diff.\n",
        "options": {"axis": "coding"},
    }
    kwargs.update(overrides)
    return runs.create_run(host, **kwargs)  # type: ignore[arg-type]


def test_a_run_directory_is_created_with_meta_and_verbatim_briefing(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)

    run = _create(host, repo, briefing="Do the thing.\nExactly this.\n")

    assert run.directory.is_dir()
    assert run.meta_path.exists()
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    assert meta["role"] == "reviewer"
    assert meta["profile"] == "proxy"
    assert meta["cwd"] == str(repo.resolve())
    assert meta["options"] == {"axis": "coding"}

    assert run.briefing_path.read_text(encoding="utf-8") == (
        "Do the thing.\nExactly this.\n"
    )


def test_a_dirty_repository_records_head_and_dirty_files(
    host: FakeHost, repo: Path
) -> None:
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    _stub_dirty_repo(host, sha="b" * 40)

    baseline = runs.record_baseline(host, repo)

    assert baseline.is_repo is True
    assert baseline.head == "b" * 40
    assert baseline.dirty == ("dirty.txt", "new.txt")


def test_a_dirty_repository_baseline_is_written_by_create_run(
    host: FakeHost, repo: Path
) -> None:
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    _stub_dirty_repo(host, sha="c" * 40)

    run = _create(host, repo)

    baseline = json.loads(run.baseline_path.read_text(encoding="utf-8"))
    assert baseline["is_repo"] is True
    assert baseline["head"] == "c" * 40
    assert baseline["dirty"] == ["dirty.txt", "new.txt"]


def test_a_non_repository_records_is_repo_false_and_does_not_raise(
    host: FakeHost, tmp_path: Path
) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    _stub_non_repo(host)

    baseline = runs.record_baseline(host, not_a_repo)

    assert baseline == runs.Baseline(is_repo=False, head=None, dirty=())


def test_the_run_id_sorts_by_time_and_holds_no_briefing_text(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    host.suffixes = ["aaaaaa", "bbbbbb"]
    secret_briefing = "SECRET_BRIEFING_MARKER do not leak this\n"

    first = _create(host, repo, briefing=secret_briefing)
    second = _create(
        host, repo, briefing=secret_briefing, allow_shared_cwd=True
    )

    assert first.run_id < second.run_id
    assert "SECRET_BRIEFING_MARKER" not in first.run_id
    assert "SECRET_BRIEFING_MARKER" not in second.run_id


def test_a_second_run_in_the_same_cwd_is_refused_while_the_first_is_in_flight(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    _create(host, repo)

    with pytest.raises(runs.ConcurrentRunError, match="--allow-shared-cwd"):
        _create(host, repo)


def test_the_override_permits_a_second_run_in_the_same_cwd(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    first = _create(host, repo)
    second = _create(host, repo, allow_shared_cwd=True)

    assert first.run_id != second.run_id
    assert first.directory.is_dir()
    assert second.directory.is_dir()


def test_a_finished_run_is_not_in_flight(host: FakeHost, repo: Path) -> None:
    _stub_clean_repo(host)
    first = _create(host, repo)
    first.result_path.write_text("{}\n", encoding="utf-8")

    # No ConcurrentRunError now that the first Run has a result.
    second = _create(host, repo)
    assert second.run_id != first.run_id


def test_a_dead_recorded_pid_is_not_in_flight(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    first = _create(host, repo)
    meta = json.loads(first.meta_path.read_text(encoding="utf-8"))
    meta["pid"] = 999_999
    first.meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert host.pid_alive(999_999) is False

    second = _create(host, repo)
    assert second.run_id != first.run_id


def test_an_alive_recorded_pid_keeps_a_run_in_flight(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    first = _create(host, repo)
    meta = json.loads(first.meta_path.read_text(encoding="utf-8"))
    meta["pid"] = 4321
    first.meta_path.write_text(json.dumps(meta), encoding="utf-8")
    host.alive_pids.add(4321)

    with pytest.raises(runs.ConcurrentRunError, match="--allow-shared-cwd"):
        _create(host, repo)


def test_a_driver_pid_keeps_a_run_in_flight_past_the_grace_period(
    host: FakeHost, repo: Path
) -> None:
    """Regression. A `--wait` Dispatch recorded no pid at all.

    So after 120 seconds a healthy foreground Run read `abandoned`, and the
    concurrency guard stopped seeing it. Measured 2026-08-01: 4 Runs in the
    store carry `pid: null` with no result.
    """
    _stub_clean_repo(host)
    run = _create(host, repo)
    runs.record_driver_pid(run, 4321)
    host.alive_pids.add(4321)

    host.clock += runs.NO_PID_GRACE_SECONDS + 10

    assert runs.is_in_flight(run.directory, host) is True
    with pytest.raises(runs.ConcurrentRunError, match="--allow-shared-cwd"):
        _create(host, repo)


def test_a_driver_pid_is_written_under_both_keys(
    host: FakeHost, repo: Path
) -> None:
    """A Run directory written by this build still reads on an older one."""
    _stub_clean_repo(host)
    run = _create(host, repo)

    runs.record_driver_pid(run, 4321)

    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    assert meta["driver_pid"] == 4321
    assert meta["pid"] == 4321


def test_a_run_from_an_older_build_still_reads_its_pid(
    host: FakeHost, repo: Path
) -> None:
    """`driver_pid` is absent on a Run written before this change."""
    _stub_clean_repo(host)
    run = _create(host, repo)
    meta = json.loads(run.meta_path.read_text(encoding="utf-8"))
    meta["pid"] = 4321
    meta.pop("driver_pid", None)
    run.meta_path.write_text(json.dumps(meta), encoding="utf-8")
    host.alive_pids.add(4321)
    host.clock += runs.NO_PID_GRACE_SECONDS + 10

    assert runs.is_in_flight(run.directory, host) is True


def test_a_worker_pid_is_recorded_and_cleared(
    host: FakeHost, repo: Path
) -> None:
    """The worker's own pid was never recorded, so `is the worker alive` had
    no answer even in principle."""
    _stub_clean_repo(host)
    run = _create(host, repo)

    runs.record_worker_pid(run, 5555)
    assert runs.read_meta_pids(run.directory)["worker_pid"] == 5555

    runs.record_worker_pid(run, None)
    assert runs.read_meta_pids(run.directory)["worker_pid"] is None


def test_latest_by_cwd_symlink_points_at_the_newest_run(
    host: FakeHost, repo: Path, state_home: Path
) -> None:
    _stub_clean_repo(host)
    first = _create(host, repo)
    link = state_home / "runs" / "latest-by-cwd" / runs._cwd_hash(repo)
    assert link.resolve() == first.directory.resolve()

    second = _create(host, repo, allow_shared_cwd=True)
    assert link.resolve() == second.directory.resolve()


def test_loading_an_unknown_run_id_raises_a_clear_error(host: FakeHost) -> None:
    with pytest.raises(runs.UnknownRun, match="nope-not-real"):
        runs.load_run("nope-not-real")


def test_a_loaded_run_matches_the_created_run(
    host: FakeHost, repo: Path
) -> None:
    _stub_clean_repo(host)
    created = _create(host, repo)
    loaded = runs.load_run(created.run_id)

    assert loaded.run_id == created.run_id
    assert loaded.role == created.role
    assert loaded.profile == created.profile
    assert loaded.cwd == created.cwd.resolve()


def test_no_git_command_in_the_module_writes(
    host: FakeHost, repo: Path
) -> None:
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    _stub_dirty_repo(host)
    _create(host, repo)
    runs.record_baseline(host, repo)

    git_commands = [cmd for cmd in host.captured if cmd and cmd[0] == "git"]
    assert git_commands, "expected at least one git command to be captured"
    for cmd in git_commands:
        subcommand = cmd[1]
        assert subcommand in READ_ONLY_GIT_SUBCOMMANDS, (
            f"non read-only git subcommand issued: {cmd}"
        )


def test_the_baseline_parses_real_git_output(repo: Path) -> None:
    """The porcelain parser must work against real git, not only a stub.

    Every other test here feeds recorded output through the fake Host. That
    proves the plumbing and not the parsing. This one uses the real Host and
    a real repository, so a change in git's porcelain format fails a test.
    """
    from lane.host import RealHost

    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
    (repo / "fresh.txt").write_text("new\n", encoding="utf-8")
    nested = repo / "sub"
    nested.mkdir()
    (nested / "deep.txt").write_text("deep\n", encoding="utf-8")

    baseline = runs.record_baseline(RealHost(), repo)

    assert baseline.is_repo is True
    assert baseline.head is not None
    assert len(baseline.head) >= 7
    assert set(baseline.dirty) == {"tracked.txt", "fresh.txt", "sub/deep.txt"}


def test_a_clean_real_repository_reports_no_dirt(repo: Path) -> None:
    from lane.host import RealHost

    baseline = runs.record_baseline(RealHost(), repo)
    assert baseline.is_repo is True
    assert baseline.dirty == ()


def test_a_run_without_a_pid_stops_blocking_after_the_grace_period(
    host: FakeHost, tmp_path: Path
) -> None:
    """Regression. A Run that dies before it spawns must not block for ever.

    Nothing can prove a pid-less Run dead, so a grace period does it.
    """
    
    host.on_ok("rev-parse HEAD", "abc1234\n")
    host.on_ok("status --porcelain", "")
    work = tmp_path / "work"
    work.mkdir()

    run = runs.create_run(
        host,
        role="implementer",
        cwd=work,
        profile="proxy",
        briefing="do the thing",
        options={},
    )
    assert runs.is_in_flight(run.directory, host) is True

    host.clock += runs.NO_PID_GRACE_SECONDS + 10
    assert runs.is_in_flight(run.directory, host) is False


def test_lane_list_reports_a_live_wait_run_as_running(
    host: FakeHost, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole point of recording a Driver pid on the foreground path.

    Before this, `lane list` called a healthy `--wait` Dispatch `abandoned`
    once the grace period passed.
    """
    import argparse

    from lane.report import list_runs

    _stub_clean_repo(host)
    run = _create(host, repo)
    runs.record_driver_pid(run, 4321)
    host.alive_pids.add(4321)
    host.clock += runs.NO_PID_GRACE_SECONDS + 10

    list_runs(argparse.Namespace(cwd=None, limit=20, format="json"), host)

    document = json.loads(capsys.readouterr().out)
    rows = {entry["run_id"]: entry["status"] for entry in document["runs"]}
    assert rows[run.run_id] == "running"
