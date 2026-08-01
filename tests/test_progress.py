"""The Progress Record: stated, never judged.

A Run in flight answers "is this working" with figures. It answers "is this
stalled" with nothing at all, on purpose. See ADR 0009 and ADR 0011.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lane import progress, runs
from lane.launch import should_store
from tests.conftest import FakeHost


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "state"
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(target))
    return target


def _run(host: FakeHost, tmp_path: Path) -> runs.Run:
    directory = runs.runs_root() / "run-progress"
    directory.mkdir(parents=True)
    return runs.Run(
        run_id="run-progress",
        directory=directory,
        role="implementer",
        cwd=tmp_path,
        profile="proxy",
        created=host.now(),
    )


def test_an_assistant_event_counts_a_turn(host: FakeHost, tmp_path: Path) -> None:
    writer = progress.ProgressWriter(_run(host, tmp_path), host, 1)

    writer.on_event({"type": "system"})
    writer.on_event({"type": "assistant"})
    writer.on_event({"type": "assistant"})

    assert writer.progress.turns_so_far == 2
    assert writer.progress.last_event_kind == "assistant"


def test_a_chunk_event_advances_the_clock_without_a_turn(
    host: FakeHost, tmp_path: Path
) -> None:
    """The whole reason chunk events are consumed.

    Without them a Lane thinking for six minutes on one turn emits nothing,
    and "no activity" would describe the format rather than the Lane.
    """
    writer = progress.ProgressWriter(_run(host, tmp_path), host, 1)
    writer.on_event({"type": "assistant"})
    after_turn = writer.progress.last_activity_at

    writer.on_event({"type": "stream_event"})

    assert writer.progress.turns_so_far == 1, "a chunk is not a turn"
    assert writer.progress.last_activity_at is not None
    assert after_turn is not None
    assert writer.progress.last_activity_at > after_turn


def test_a_chunk_event_is_never_stored() -> None:
    """Consumed, not kept. One chunk per token would bury the transcript."""
    assert should_store({"type": "assistant"}) is True
    assert should_store({"type": "result"}) is True
    assert should_store({"type": "stream_event"}) is False


def test_output_tokens_are_read_defensively(
    host: FakeHost, tmp_path: Path
) -> None:
    """A stream event is the harness's shape, not ours. An unknown key must
    never raise inside a running Lane."""
    writer = progress.ProgressWriter(_run(host, tmp_path), host, 1)

    writer.on_event({"type": "assistant", "message": {"usage": {"output_tokens": 12}}})
    writer.on_event({"type": "assistant", "message": "not a dict"})
    writer.on_event({"type": "assistant", "message": {"usage": None}})
    writer.on_event({"type": "assistant"})

    assert writer.progress.output_tokens_seen == 12


def test_the_record_is_written_at_most_once_an_interval(
    host: FakeHost, tmp_path: Path
) -> None:
    """A write per chunk would spend a Run's wall clock on the filesystem."""
    run = _run(host, tmp_path)
    writer = progress.ProgressWriter(run, host, 1, interval=1_000_000.0)

    for _ in range(20):
        writer.on_event({"type": "stream_event"})

    on_disk = progress.read_progress(run)
    assert on_disk is not None
    assert on_disk.turns_so_far == 0
    assert writer.progress.last_event_kind == "stream_event"


def test_finishing_clears_the_record(host: FakeHost, tmp_path: Path) -> None:
    """A finished Run states its Result. Two truths is one too many."""
    run = _run(host, tmp_path)
    writer = progress.ProgressWriter(run, host, 1)
    assert progress.read_progress(run) is not None

    writer.finish()

    assert progress.read_progress(run) is None


def test_a_broken_record_reads_as_absent(host: FakeHost, tmp_path: Path) -> None:
    """A half-written record is not an error. It is a Run that is moving."""
    run = _run(host, tmp_path)
    progress.progress_path(run).write_text('{"attempt": 1, "tur', encoding="utf-8")

    assert progress.read_progress(run) is None


def test_the_record_round_trips_through_disk(
    host: FakeHost, tmp_path: Path
) -> None:
    run = _run(host, tmp_path)
    writer = progress.ProgressWriter(run, host, 2, interval=0.0)
    writer.on_start(5555)
    writer.on_event({"type": "assistant"})

    body = json.loads(progress.progress_path(run).read_text(encoding="utf-8"))

    assert body["attempt"] == 2
    assert body["worker_pid"] == 5555
    assert body["turns_so_far"] == 1
