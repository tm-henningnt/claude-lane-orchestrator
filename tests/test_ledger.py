"""The ledger and the advice list.

Concurrency and spend are advice, never enforcement. Every test here
checks that a function reports data and never refuses, queues or raises
to stop a Dispatch. See `spec.md`, section "Advice, never enforcement".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lane import ledger, runs
from tests.conftest import FakeHost


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "state"
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(target))
    return target


def _make_run(host: FakeHost, cwd: Path, run_id: str, role: str = "implementer") -> runs.Run:
    directory = runs.runs_root() / run_id
    directory.mkdir(parents=True)
    return runs.Run(
        run_id=run_id,
        directory=directory,
        role=role,
        cwd=cwd,
        profile="proxy",
        created=host.now(),
    )


def _write_meta(run: runs.Run, *, pid: int | None) -> None:
    import json

    meta = {
        "run_id": run.run_id,
        "role": run.role,
        "cwd": str(run.cwd),
        "profile": run.profile,
        "options": {},
        "created": run.created,
        "pid": pid,
    }
    run.meta_path.write_text(json.dumps(meta), encoding="utf-8")


def test_three_runs_in_flight_are_all_counted_and_advised(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    for index in range(3):
        run = _make_run(host, cwd, f"run-{index}")
        pid = 5000 + index
        host.alive_pids.add(pid)
        _write_meta(run, pid=pid)
        ledger.record_run(run, pid=pid)

    assert ledger.lanes_in_flight(host) == 3

    advice = ledger.build_advice(host)
    assert any("3 Lane(s) in flight" in line for line in advice)


def test_a_dead_pid_with_no_result_is_abandoned_not_running(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-dead")
    pid = 6001
    _write_meta(run, pid=pid)
    ledger.record_run(run, pid=pid)
    # pid was never added to host.alive_pids, so it reads as dead.

    marked = ledger.mark_abandoned(host)

    assert marked == ["run-dead"]
    assert ledger.load_ledger()["run-dead"].state == ledger.STATE_ABANDONED
    assert ledger.lanes_in_flight(host) == 0


def test_a_finished_run_is_not_marked_abandoned(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-finished")
    pid = 6002
    _write_meta(run, pid=pid)
    run.result_path.write_text("{}", encoding="utf-8")
    ledger.record_run(run, pid=pid, state=ledger.STATE_FINISHED)

    marked = ledger.mark_abandoned(host)

    assert marked == []
    assert ledger.load_ledger()["run-finished"].state == ledger.STATE_FINISHED


def test_session_spend_sums_recorded_attempt_costs(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run_a = _make_run(host, cwd, "run-a")
    run_b = _make_run(host, cwd, "run-b")
    ledger.record_run(run_a, pid=None)
    ledger.record_run(run_b, pid=None)

    ledger.record_attempt_cost("run-a", 1.25)
    ledger.record_attempt_cost("run-a", 0.75)
    ledger.record_attempt_cost("run-b", 2.0)

    assert ledger.session_spend() == pytest.approx(4.0)


def test_an_exceeded_soft_ceiling_advises_and_still_permits(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    for index in range(6):
        run = _make_run(host, cwd, f"run-{index}")
        pid = 7000 + index
        host.alive_pids.add(pid)
        _write_meta(run, pid=pid)
        ledger.record_run(run, pid=pid)

    advice = ledger.build_advice(host, soft_ceiling_lanes=5)

    assert any("passes the soft ceiling of 5" in line for line in advice)
    # The operator's decision: exceeding a ceiling changes nothing else.
    # No function here returns a refusal, a queue token or raises.
    assert ledger.lanes_in_flight(host) == 6
    marked = ledger.mark_abandoned(host)
    assert marked == []  # every pid is still alive; none are abandoned


def test_a_dispatch_far_above_median_is_flagged_a_near_median_one_is_not(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    for index, cost in enumerate([1.0, 1.0, 1.0, 1.0, 1.0]):
        run = _make_run(host, cwd, f"run-median-{index}")
        _write_meta(run, pid=None)
        run.result_path.write_text("{}", encoding="utf-8")
        ledger.record_run(run, pid=None, state=ledger.STATE_FINISHED)
        ledger.record_attempt_cost(run.run_id, cost)

    near_median_advice = ledger.build_advice(host, dispatch_cost_usd=1.1)
    assert not any("recent median" in line for line in near_median_advice)

    outlier_advice = ledger.build_advice(host, dispatch_cost_usd=5.0)
    assert any("recent median" in line for line in outlier_advice)


def test_an_empty_ledger_gives_sensible_advice_without_raising(
    host: FakeHost,
) -> None:
    advice = ledger.build_advice(host, dispatch_cost_usd=3.0)

    assert any("0 Lane(s) in flight" in line for line in advice)
    assert any("session spend so far: $0.00" in line for line in advice)
    assert ledger.session_spend() == 0.0
    assert ledger.recent_median_cost() is None
    assert ledger.lanes_in_flight(host) == 0
    assert ledger.mark_abandoned(host) == []


def test_the_ledger_survives_two_entries_written_and_read_back(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run_a = _make_run(host, cwd, "run-first")
    run_b = _make_run(host, cwd, "run-second")

    ledger.record_run(run_a, pid=None, state=ledger.STATE_RUNNING)
    ledger.record_run(run_b, pid=None, state=ledger.STATE_RUNNING)

    entries = ledger.load_ledger()
    assert set(entries) == {"run-first", "run-second"}
    assert entries["run-first"].role == "implementer"
    assert entries["run-second"].role == "implementer"
