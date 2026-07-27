"""The Artifact, and the acceptance command.

The `repo` fixture gives a real git repository with one commit. Most tests
here use `lane.host.RealHost` against that repository, because a stub would
prove the plumbing and not the parsing of real `git diff` output. The fake
Host is used only where an odd exit code must be forced.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lane import artifact
from lane.host import RealHost
from lane.runs import Baseline, Run
from tests.conftest import FakeHost

READ_ONLY_GIT_SUBCOMMANDS = ("status", "diff", "rev-parse")


def _make_run(directory: Path, cwd: Path) -> Run:
    directory.mkdir(parents=True, exist_ok=True)
    return Run(
        run_id="20260101T000000000000-aaaaaa",
        directory=directory,
        role="implementer",
        cwd=cwd,
        profile="proxy",
        created=1_800_000_000.0,
    )


def test_edit_with_preexisting_dirty_names_only_the_edited_file(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "already-dirty.txt").write_text("pre-existing change\n", encoding="utf-8")
    baseline = Baseline(is_repo=True, head=_head(repo), dirty=("already-dirty.txt",))

    (repo / "tracked.txt").write_text("edited\n", encoding="utf-8")

    run = _make_run(tmp_path / "run", repo)
    summary = artifact.capture_artifact(RealHost(), run, baseline)

    assert summary.paths == ("tracked.txt",)
    assert summary.files_changed == 1
    diff_text = run.artifact_path.read_text(encoding="utf-8")
    assert "tracked.txt" in diff_text
    assert "already-dirty.txt" not in diff_text


def test_new_untracked_file_appears_preexisting_untracked_does_not(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "pre-existing.txt").write_text("was already here\n", encoding="utf-8")
    baseline = Baseline(is_repo=True, head=_head(repo), dirty=("pre-existing.txt",))

    (repo / "new-file.txt").write_text("brand new\n", encoding="utf-8")

    run = _make_run(tmp_path / "run", repo)
    summary = artifact.capture_artifact(RealHost(), run, baseline)

    assert summary.paths == ("new-file.txt",)
    assert "pre-existing.txt" not in run.artifact_path.read_text(encoding="utf-8")


def test_files_changed_insertions_deletions_for_a_known_edit(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "tracked.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    baseline = Baseline(is_repo=True, head=_head(repo), dirty=())

    run = _make_run(tmp_path / "run", repo)
    summary = artifact.capture_artifact(RealHost(), run, baseline)

    assert summary.files_changed == 1
    # "one\n" (the seeded content) is unchanged; two new lines are added.
    assert summary.insertions == 2
    assert summary.deletions == 0


def test_failing_acceptance_reports_unverified_with_real_exit_code(
    repo: Path, tmp_path: Path
) -> None:
    run = _make_run(tmp_path / "run", repo)
    record = artifact.run_acceptance(RealHost(), run, ["false"])

    assert record is not None
    assert record.exit_code == 1
    assert artifact.is_verified(record) is False
    stored = json.loads(run.accept_path.read_text(encoding="utf-8"))
    assert stored["exit_code"] == 1
    assert stored["verified"] is False


def test_passing_acceptance_reports_verified(repo: Path, tmp_path: Path) -> None:
    run = _make_run(tmp_path / "run", repo)
    record = artifact.run_acceptance(RealHost(), run, ["true"])

    assert record is not None
    assert artifact.is_verified(record) is True
    stored = json.loads(run.accept_path.read_text(encoding="utf-8"))
    assert stored["verified"] is True


def test_no_acceptance_command_is_unverified_with_a_null_record(
    repo: Path, tmp_path: Path
) -> None:
    run = _make_run(tmp_path / "run", repo)
    record = artifact.run_acceptance(RealHost(), run, None)

    assert record is None
    assert artifact.is_verified(record) is False
    assert run.accept_path.read_text(encoding="utf-8").strip() == "null"


def test_non_repository_cwd_produces_an_empty_artifact_without_raising(
    tmp_path: Path,
) -> None:
    non_repo = tmp_path / "plain"
    non_repo.mkdir()
    baseline = Baseline(is_repo=False, head=None, dirty=())

    run = _make_run(tmp_path / "run", non_repo)
    summary = artifact.capture_artifact(RealHost(), run, baseline)

    assert summary.empty
    assert summary.files_changed == 0
    assert run.artifact_path.read_text(encoding="utf-8") == ""


def test_empty_artifact_with_reported_success_sets_the_warning(
    repo: Path, tmp_path: Path
) -> None:
    baseline = Baseline(is_repo=True, head=_head(repo), dirty=())
    run = _make_run(tmp_path / "run", repo)
    summary = artifact.capture_artifact(RealHost(), run, baseline)

    assert summary.empty
    assert (
        artifact.cold_result_warning(summary, lane_reported_success=True) is True
    )
    assert (
        artifact.cold_result_warning(summary, lane_reported_success=False) is False
    )


def test_very_long_acceptance_output_is_truncated(
    repo: Path, tmp_path: Path
) -> None:
    run = _make_run(tmp_path / "run", repo)
    over_cap = artifact.ACCEPT_OUTPUT_CAP + 1000
    record = artifact.run_acceptance(
        RealHost(),
        run,
        ["python3", "-c", f"print('x' * {over_cap})"],
    )

    assert record is not None
    assert record.stdout_truncated is True
    assert len(record.stdout) == artifact.ACCEPT_OUTPUT_CAP
    stored = json.loads(run.accept_path.read_text(encoding="utf-8"))
    assert stored["stdout_truncated"] is True


def test_every_git_command_issued_is_read_only(tmp_path: Path) -> None:
    host = FakeHost()
    host.on_ok("status --porcelain", " M edited.txt\n?? new.txt\n")
    host.on_ok("diff", "diff --git a/edited.txt b/edited.txt\n+x\n")

    baseline = Baseline(is_repo=True, head="a" * 40, dirty=())
    run = _make_run(tmp_path / "run", tmp_path / "cwd")
    (tmp_path / "cwd").mkdir()

    artifact.capture_artifact(host, run, baseline)
    artifact.run_acceptance(host, run, ["echo", "ok"])

    for cmd in host.captured:
        if cmd[0] != "git":
            continue
        subcommand = cmd[1]
        assert subcommand in READ_ONLY_GIT_SUBCOMMANDS, (
            f"non-read-only git subcommand issued: {cmd}"
        )


def _head(repo: Path) -> str:
    result = RealHost().capture(["git", "rev-parse", "HEAD"], cwd=repo)
    assert result.ok
    return result.stdout.strip()


def test_counts_are_exact_for_lines_that_look_like_diff_headers(
    repo: Path, tmp_path: Path
) -> None:
    """Regression. A removed `---` line renders as `----` in a diff.

    An earlier counter skipped it as a file header. Measured 2026-07-27: a
    four-line deletion counted as two. Markdown and YAML hold such lines
    often, so the counter now reads `git diff --numstat`.
    """
    from lane.host import RealHost

    real = RealHost()
    target = repo / "notes.md"
    target.write_text("a\n---\nb\n--\nc\n+++\n", encoding="utf-8")
    real.capture(["git", "add", "-A"], cwd=repo)
    real.capture(["git", "commit", "-qm", "add notes"], cwd=repo)
    head = real.capture(["git", "rev-parse", "HEAD"], cwd=repo).stdout.strip()

    target.write_text("a\nb\n", encoding="utf-8")

    run = _make_run(tmp_path / "run", repo)
    baseline = Baseline(is_repo=True, head=head, dirty=())
    summary = artifact.capture_artifact(real, run, baseline)

    assert summary.paths == ("notes.md",)
    assert (summary.insertions, summary.deletions) == (0, 4)


def test_ignored_files_stay_out_of_the_artifact(repo: Path, tmp_path: Path) -> None:
    """Build output must not reach the Artifact the orchestrator judges.

    A Lane runs the acceptance command, which writes caches. Measured
    2026-07-27: a real Dispatch reported three changed files, two of them
    `__pycache__` entries, because the test repository had no `.gitignore`.
    Git already excludes ignored paths, so this test holds that line against
    a future change to the status flags.
    """
    real = RealHost()
    (repo / ".gitignore").write_text("__pycache__/\n*.log\n", encoding="utf-8")
    real.capture(["git", "add", "-A"], cwd=repo)
    real.capture(["git", "commit", "-qm", "add gitignore"], cwd=repo)
    head = real.capture(["git", "rev-parse", "HEAD"], cwd=repo).stdout.strip()

    (repo / "tracked.txt").write_text("real work\n", encoding="utf-8")
    cache = repo / "__pycache__"
    cache.mkdir()
    (cache / "calc.pyc").write_bytes(b"\x00binary junk")
    (repo / "run.log").write_text("noise\n", encoding="utf-8")

    run = _make_run(tmp_path / "run", repo)
    summary = artifact.capture_artifact(
        real, run, Baseline(is_repo=True, head=head, dirty=())
    )

    assert summary.paths == ("tracked.txt",)
    assert summary.files_changed == 1
    body = run.artifact_path.read_text(encoding="utf-8")
    assert "__pycache__" not in body
    assert "run.log" not in body
