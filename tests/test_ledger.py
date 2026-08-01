"""The ledger and the advice list.

Concurrency and spend are advice, never enforcement. Every test here
checks that a function reports data and never refuses, queues or raises
to stop a Dispatch. See `spec.md`, section "Advice, never enforcement".
"""

from __future__ import annotations

import json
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


def test_mark_finished_stamps_the_terminal_state(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-done")
    ledger.record_run(run, pid=None)
    assert ledger.load_ledger()["run-done"].state == ledger.STATE_RUNNING

    ledger.mark_finished(run.run_id)

    assert ledger.load_ledger()["run-done"].state == ledger.STATE_FINISHED


def test_mark_finished_keeps_the_cost_and_the_draws(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-costed")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(
        run.run_id, 1.25, allowance="provider:a", at=host.now()
    )

    ledger.mark_finished(run.run_id)

    entry = ledger.load_ledger()["run-costed"]
    assert entry.state == ledger.STATE_FINISHED
    assert entry.cost_usd == 1.25
    assert len(entry.draws) == 1


def test_mark_finished_on_an_unknown_run_changes_nothing(
    host: FakeHost, tmp_path: Path
) -> None:
    """Advice never raises. A pruned row must not break a finishing walk."""
    ledger.mark_finished("run-that-was-pruned")

    assert ledger.load_ledger() == {}


def test_recorded_cost_total_sums_every_kind_of_draw(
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

    assert ledger.recorded_cost_total() == pytest.approx(4.0)


# --- a Billed Draw is not a Reference Burn ---------------------------------


def _draw(
    host: FakeHost,
    run_id: str,
    cost: float,
    *,
    allowance: str,
    cost_basis: str,
    rate_is_list_price: bool,
) -> None:
    ledger.record_attempt_cost(
        run_id,
        cost,
        allowance=allowance,
        at=host.now(),
        cost_basis=cost_basis,
        rate_is_list_price=rate_is_list_price,
    )


def test_a_flat_rate_night_is_never_billed(host: FakeHost, tmp_path: Path) -> None:
    """The reported defect. Measured 2026-08-01: the ledger read $227.10 and
    passed a $20.00 ceiling on a night that billed nothing."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-subscription")
    _write_meta(run, pid=None)
    ledger.record_run(run, pid=None)
    for _ in range(10):
        _draw(
            host,
            run.run_id,
            22.71,
            allowance="credential:A_SEAT",
            cost_basis="flat_rate",
            rate_is_list_price=True,
        )

    report = ledger.spend_report()

    assert report["billed_usd"] == pytest.approx(0.0)
    assert report["reference_burn_usd"] == pytest.approx(227.10)
    advice = ledger.build_advice(host, soft_ceiling_session_usd=20.0)
    assert not any("passes the soft ceiling of $" in line for line in advice)


def test_a_metered_draw_is_billed_and_meets_the_ceiling(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-metered")
    _write_meta(run, pid=None)
    ledger.record_run(run, pid=None)
    _draw(
        host,
        run.run_id,
        25.0,
        allowance="credential:B_KEY",
        cost_basis="metered",
        rate_is_list_price=False,
    )

    report = ledger.spend_report()

    assert report["billed_usd"] == pytest.approx(25.0)
    advice = ledger.build_advice(host, soft_ceiling_session_usd=20.0)
    assert any("passes the soft ceiling of $20.00" in line for line in advice)


def test_a_burn_figure_is_never_added_to_a_billed_figure(
    host: FakeHost, tmp_path: Path
) -> None:
    """The invariant. Two different claims, never one sum."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-mixed")
    ledger.record_run(run, pid=None)
    _draw(
        host, run.run_id, 3.0,
        allowance="credential:B_KEY", cost_basis="metered",
        rate_is_list_price=False,
    )
    _draw(
        host, run.run_id, 100.0,
        allowance="credential:A_SEAT", cost_basis="flat_rate",
        rate_is_list_price=True,
    )

    report = ledger.spend_report()

    assert report["billed_usd"] == pytest.approx(3.0)
    assert report["reference_burn_usd"] == pytest.approx(100.0)
    assert report["billed_usd"] != pytest.approx(103.0)


def test_the_burn_is_reported_per_allowance_and_per_cost_basis(
    host: FakeHost, tmp_path: Path
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-split")
    ledger.record_run(run, pid=None)
    _draw(
        host, run.run_id, 10.0,
        allowance="credential:A_SEAT", cost_basis="flat_rate",
        rate_is_list_price=True,
    )
    _draw(
        host, run.run_id, 5.0,
        allowance="credential:C_SEAT", cost_basis="flat_rate",
        rate_is_list_price=True,
    )
    _draw(
        host, run.run_id, 1.0,
        allowance="provider:free-host", cost_basis="free",
        rate_is_list_price=True,
    )

    report = ledger.spend_report()

    assert report["reference_burn_by_allowance"] == {
        "credential:A_SEAT": pytest.approx(10.0),
        "credential:C_SEAT": pytest.approx(5.0),
        "provider:free-host": pytest.approx(1.0),
    }
    assert report["reference_burn_by_cost_basis"] == {
        "flat_rate": pytest.approx(15.0),
        "free": pytest.approx(1.0),
    }


def test_a_draw_from_an_older_build_reads_unclassified(
    host: FakeHost, tmp_path: Path
) -> None:
    """A row written before this change states neither field.

    It is not billed and it is not burn: nothing recorded which it was. Say so
    rather than guessing, and keep it out of the ceiling, which exists to bound
    what is spent next.
    """
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-legacy")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(
        run.run_id, 9.0, allowance="credential:A_SEAT", at=host.now()
    )

    report = ledger.spend_report()

    assert report["billed_usd"] == pytest.approx(0.0)
    assert report["reference_burn_usd"] == pytest.approx(0.0)
    assert report["unclassified_usd"] == pytest.approx(9.0)


def test_a_route_stating_no_rate_counts_as_billed(
    host: FakeHost, tmp_path: Path
) -> None:
    """An unstated cost is treated as spend, at the moment it is recorded."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-unstated")
    ledger.record_run(run, pid=None)
    _draw(
        host, run.run_id, 4.0,
        allowance="provider:mystery", cost_basis="unknown",
        rate_is_list_price=False,
    )

    assert ledger.spend_report()["billed_usd"] == pytest.approx(4.0)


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
    assert any("session billed so far: $0.00" in line for line in advice)
    assert ledger.recorded_cost_total() == 0.0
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


def test_concurrent_writers_lose_no_entries(
    tmp_path: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression. Several Lanes run at once by design.

    The first version read, changed and wrote the ledger with no lock, so
    two Dispatches overwrote each other. A sequential test could not see it.
    """
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path / "state"))
    writers = 24

    def write(index: int) -> None:
        run = runs.Run(
            run_id=f"20260101T0000000000{index:02d}-aaaaaa",
            directory=tmp_path / f"run{index}",
            role="implementer",
            cwd=tmp_path / "work",
            profile="proxy",
            created=1_800_000_000.0 + index,
        )
        ledger.record_run(run, pid=5000 + index)
        ledger.record_attempt_cost(run.run_id, 0.25)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(writers)))

    entries = ledger.load_ledger()
    assert len(entries) == writers, "an unlocked update lost a row"
    assert ledger.recorded_cost_total() == pytest.approx(0.25 * writers)


def test_the_ledger_is_replaced_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A part-written ledger would break every other Run that reads it."""
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path / "state"))
    run = runs.Run(
        run_id="20260101T000000000000-aaaaaa",
        directory=tmp_path / "run",
        role="bulk",
        cwd=tmp_path / "work",
        profile="proxy",
        created=1_800_000_000.0,
    )
    ledger.record_run(run, pid=4242)
    path = ledger.ledger_path()
    assert json.loads(path.read_text())  # parses, so it was never truncated
    leftovers = list(path.parent.glob(f"{path.name}.new.*"))
    assert leftovers == [], "a temporary file was left behind"


# --- per-Allowance counters -----------------------------------------------
#
# These report a count. They never refuse: Selection decides what a count
# means and raises `NoRoute`. See ADR 0008.


def test_a_draw_is_recorded_per_attempt_and_survives_a_reread(
    host: FakeHost, tmp_path: Path
) -> None:
    """A Run can draw on several Allowances, because the walk moves Route."""
    run = _make_run(host, tmp_path, "20260728-aaaaaa")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(run.run_id, 0.10, allowance="seat-one", at=100.0)
    ledger.record_attempt_cost(run.run_id, 0.20, allowance="seat-two", at=200.0)

    entry = ledger.load_ledger()[run.run_id]
    assert [draw.allowance for draw in entry.draws] == ["seat-one", "seat-two"]
    assert [draw.at for draw in entry.draws] == [100.0, 200.0]
    assert entry.cost_usd == pytest.approx(0.30)


def test_recording_a_run_again_keeps_the_draws_it_already_made(
    host: FakeHost, tmp_path: Path
) -> None:
    """Regression shape. `record_run` runs again when a supervisor takes over."""
    run = _make_run(host, tmp_path, "20260728-bbbbbb")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(run.run_id, 0.10, allowance="seat-one", at=100.0)
    ledger.record_run(run, pid=4321)
    entry = ledger.load_ledger()[run.run_id]
    assert [draw.allowance for draw in entry.draws] == ["seat-one"]
    assert entry.cost_usd == pytest.approx(0.10)


def test_attempts_on_counts_inside_the_window_only(
    host: FakeHost, tmp_path: Path
) -> None:
    run = _make_run(host, tmp_path, "20260728-cccccc")
    ledger.record_run(run, pid=None)
    now = host.clock
    ledger.record_attempt_cost(run.run_id, 0.0, allowance="seat", at=now - 10.0)
    ledger.record_attempt_cost(run.run_id, 0.0, allowance="seat", at=now - 5_000.0)
    ledger.record_attempt_cost(run.run_id, 0.0, allowance="other", at=now - 10.0)

    assert ledger.attempts_on(host, "seat", 3_600.0) == 1, (
        "the draw 5000 seconds ago is outside a one-hour window"
    )
    assert ledger.attempts_on(host, "seat", 86_400.0) == 2
    assert ledger.attempts_on(host, "other", 86_400.0) == 1
    assert ledger.attempts_on(host, "never-drawn", 86_400.0) == 0


def test_lanes_in_flight_on_reads_the_last_draw(
    host: FakeHost, tmp_path: Path
) -> None:
    """A Run that failed over holds the Allowance it moved to, not the first."""
    run = _make_run(host, tmp_path, "20260728-dddddd")
    _write_meta(run, pid=4100)
    host.alive_pids.add(4100)
    ledger.record_run(run, pid=4100)
    ledger.record_attempt_cost(run.run_id, 0.0, allowance="seat-one", at=100.0)
    assert ledger.lanes_in_flight_on(host, "seat-one") == 1

    ledger.record_attempt_cost(run.run_id, 0.0, allowance="seat-two", at=200.0)
    assert ledger.lanes_in_flight_on(host, "seat-one") == 0, (
        "the first Allowance is no longer occupied by this Run"
    )
    assert ledger.lanes_in_flight_on(host, "seat-two") == 1


def test_a_dead_lane_is_not_counted_against_an_allowance(
    host: FakeHost, tmp_path: Path
) -> None:
    run = _make_run(host, tmp_path, "20260728-eeeeee")
    _write_meta(run, pid=4200)
    ledger.record_run(run, pid=4200)
    ledger.record_attempt_cost(run.run_id, 0.0, allowance="seat", at=100.0)
    assert ledger.lanes_in_flight_on(host, "seat") == 0, (
        "pid 4200 was never alive, so nothing occupies the Allowance"
    )


def test_recording_cost_with_no_allowance_records_no_draw(
    host: FakeHost, tmp_path: Path
) -> None:
    """Cost recording must not require an Allowance. Advice never blocks."""
    run = _make_run(host, tmp_path, "20260728-ffffff")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(run.run_id, 0.50)
    entry = ledger.load_ledger()[run.run_id]
    assert entry.draws == ()
    assert entry.cost_usd == pytest.approx(0.50)


def test_a_legacy_row_with_no_draw_costs_reads_unclassified(
    host: FakeHost, tmp_path: Path
) -> None:
    """Regression. A draw written before this change carries no cost of its
    own, so summing draws alone lost the money entirely. ADR 0013 promises
    such a row reads as unknown, never as zero."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-legacy-shape")
    ledger.record_run(run, pid=None)
    # The shape an older build wrote: cost on the entry, a draw with neither
    # its own cost nor a rate.
    path = ledger.ledger_path()
    body = json.loads(path.read_text(encoding="utf-8"))
    body["run-legacy-shape"]["cost_usd"] = 12.0
    body["run-legacy-shape"]["draws"] = [
        {"allowance": "credential:A_SEAT", "at": host.now()}
    ]
    path.write_text(json.dumps(body), encoding="utf-8")

    report = ledger.spend_report()

    assert report["unclassified_usd"] == pytest.approx(12.0)
    assert report["billed_usd"] == pytest.approx(0.0)
    assert report["reference_burn_usd"] == pytest.approx(0.0)


def test_a_cost_recorded_with_no_allowance_reads_unclassified(
    host: FakeHost, tmp_path: Path
) -> None:
    """`record_attempt_cost` without an Allowance makes no draw at all."""
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-no-allowance")
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(run.run_id, 3.0)

    assert ledger.spend_report()["unclassified_usd"] == pytest.approx(3.0)


def test_a_passthrough_draw_is_billed_though_it_may_be_a_subscription(
    host: FakeHost, tmp_path: Path
) -> None:
    """The knowingly conservative case, pinned so nobody reads it as exact.

    Guidance derives `rate_is_list_price` from Cost Basis, so `passthrough`
    counts as money. A passthrough Route billing a subscription seat is
    over-counted, and `lane` cannot tell: a Cost Basis describes the Offering
    and never the caller's own plan. See ADR 0013.
    """
    cwd = tmp_path / "repo"
    cwd.mkdir()
    run = _make_run(host, cwd, "run-passthrough")
    ledger.record_run(run, pid=None)
    _draw(
        host, run.run_id, 2.73,
        allowance="pool:a-subscription", cost_basis="passthrough",
        rate_is_list_price=False,
    )

    report = ledger.spend_report()

    assert report["billed_usd"] == pytest.approx(2.73)
    assert report["reference_burn_usd"] == pytest.approx(0.0)
