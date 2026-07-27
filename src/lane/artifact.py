"""The Artifact, and the acceptance command.

A Result is a claim. The Artifact is the evidence. See `CONTEXT.md` for the
Result and Artifact entries.

This module computes the diff from the Baseline with read-only git commands
only: `diff` and `diff --no-index`. It never runs `add`, `commit`, `stash`,
`checkout`, `branch` or `worktree`. It also runs the caller-supplied
acceptance command through the Host and records its outcome.

Warning: the acceptance command is supplied by the caller, not by `lane`.
It runs in a tree a Lane just edited. Treat its exit code as evidence, but
treat the command itself as untrusted input.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from lane.host import Host
from lane.runs import Baseline, Run

# The only git subcommands this module may call. Both read; neither writes.
# `diff --no-index` compares two paths and touches no repository state. The
# test suite asserts every issued command against this list.
READ_ONLY_GIT_SUBCOMMANDS = ("status", "diff")

# A cap on the acceptance command's timeout, applied when the caller gives
# none. A Lane's acceptance check must not hang the Dispatch for ever.
DEFAULT_ACCEPT_TIMEOUT = 300.0

# A cap on stdout and stderr recorded from the acceptance command, in
# characters. A runaway test log must not fill the disk.
ACCEPT_OUTPUT_CAP = 100_000


@dataclass(frozen=True)
class ArtifactSummary:
    """What the Artifact holds, as a small frozen record.

    `paths` is the sorted list of changed paths, tracked and untracked,
    excluding every path the Baseline already found dirty.
    """

    files_changed: int
    insertions: int
    deletions: int
    paths: tuple[str, ...]

    @property
    def empty(self) -> bool:
        """Whether the Artifact names no changed path."""
        return self.files_changed == 0


EMPTY_SUMMARY = ArtifactSummary(
    files_changed=0, insertions=0, deletions=0, paths=()
)


@dataclass(frozen=True)
class AcceptRecord:
    """The recorded outcome of one acceptance command."""

    command: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


def _current_status(host: Host, cwd: Path) -> list[tuple[str, str]]:
    """List `(code, path)` pairs from `git status --porcelain`, read-only.

    `code` is the two-letter porcelain status. A rename keeps the new path.
    Returns an empty list when `cwd` is not a git repository.
    """
    result = host.capture(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"], cwd=cwd
    )
    if not result.ok:
        return []
    entries: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        code = line[:2]
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        entries.append((code, path))
    return entries


def _parse_numstat(text: str) -> tuple[int, int]:
    """Read insertions and deletions from `git diff --numstat` output.

    Warning: do not count `+` and `-` lines in the diff text instead. A
    removed line that holds `---` renders as `----`, which reads as a file
    header. Markdown and YAML hold such lines often. Measured 2026-07-27: a
    four-line deletion counted as two.

    A binary file reports `-` for both numbers. Count it as no lines.
    """
    insertions = 0
    deletions = 0
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        added, removed = fields[0], fields[1]
        if added.isdigit():
            insertions += int(added)
        if removed.isdigit():
            deletions += int(removed)
    return insertions, deletions


def _count_tracked_path(host: Host, cwd: Path, head: str, path: str) -> tuple[int, int]:
    """Count the change to one tracked path, from git rather than from text."""
    result = host.capture(["git", "diff", "--numstat", head, "--", path], cwd=cwd)
    return _parse_numstat(result.stdout)


def _count_untracked_path(host: Host, cwd: Path, path: str) -> tuple[int, int]:
    """Count a new file. Every line in it is an insertion."""
    result = host.capture(
        ["git", "diff", "--numstat", "--no-index", "--", "/dev/null", path],
        cwd=cwd,
    )
    return _parse_numstat(result.stdout)


def _diff_tracked_path(host: Host, cwd: Path, head: str, path: str) -> str:
    """Diff one tracked path against the Baseline's recorded HEAD."""
    result = host.capture(["git", "diff", head, "--", path], cwd=cwd)
    return result.stdout


def _diff_untracked_path(host: Host, cwd: Path, path: str) -> str:
    """Diff one untracked path against an empty file.

    `git diff --no-index` compares two paths directly. It reads no index
    and writes no repository state. Exit code 1 means the paths differ,
    which is the expected outcome here, not an error.
    """
    result = host.capture(
        ["git", "diff", "--no-index", "--", "/dev/null", path], cwd=cwd
    )
    return result.stdout


def capture_artifact(host: Host, run: Run, baseline: Baseline) -> ArtifactSummary:
    """Compute the diff from the Baseline and write it to `artifact.diff`.

    Exclude every path in `baseline.dirty`: that work predates the
    Dispatch. When `baseline.is_repo` is false, there is no diff to
    compute; write an empty file and report an empty summary.
    """
    if not baseline.is_repo or baseline.head is None:
        run.artifact_path.write_text("", encoding="utf-8")
        return EMPTY_SUMMARY

    already_dirty = set(baseline.dirty)
    entries = _current_status(host, run.cwd)

    changed_paths: list[str] = []
    diff_chunks: list[str] = []
    insertions = 0
    deletions = 0

    for code, path in sorted(entries, key=lambda pair: pair[1]):
        if path in already_dirty:
            continue
        if code == "??":
            chunk = _diff_untracked_path(host, run.cwd, path)
            added, removed = _count_untracked_path(host, run.cwd, path)
        else:
            chunk = _diff_tracked_path(host, run.cwd, baseline.head, path)
            added, removed = _count_tracked_path(
                host, run.cwd, baseline.head, path
            )
        if not chunk:
            continue
        changed_paths.append(path)
        diff_chunks.append(chunk)
        insertions += added
        deletions += removed

    run.artifact_path.write_text("".join(diff_chunks), encoding="utf-8")

    return ArtifactSummary(
        files_changed=len(changed_paths),
        insertions=insertions,
        deletions=deletions,
        paths=tuple(sorted(changed_paths)),
    )


def _truncate(text: str, cap: int) -> tuple[str, bool]:
    """Cut `text` to `cap` characters. Report whether it was cut."""
    if len(text) <= cap:
        return text, False
    return text[:cap], True


def run_acceptance(
    host: Host,
    run: Run,
    command: Sequence[str] | None,
    *,
    timeout: float | None = DEFAULT_ACCEPT_TIMEOUT,
) -> AcceptRecord | None:
    """Run the acceptance command in the Run's `cwd` and record it.

    Warning: `command` is caller-supplied. It runs in a tree a Lane just
    edited. Record its outcome; do not trust it beyond that.

    Return `None`, and write a JSON `null`, when `command` is absent.
    Silence must not read as green.
    """
    if not command:
        run.accept_path.write_text("null\n", encoding="utf-8")
        return None

    cmd = list(command)
    captured = host.capture(cmd, cwd=run.cwd, timeout=timeout)
    stdout, stdout_truncated = _truncate(captured.stdout, ACCEPT_OUTPUT_CAP)
    stderr, stderr_truncated = _truncate(captured.stderr, ACCEPT_OUTPUT_CAP)

    record = AcceptRecord(
        command=tuple(cmd),
        exit_code=captured.exit_code,
        stdout=stdout,
        stderr=stderr,
        stdout_truncated=stdout_truncated,
        stderr_truncated=stderr_truncated,
    )

    run.accept_path.write_text(
        json.dumps(
            {
                "command": list(record.command),
                "exit_code": record.exit_code,
                "stdout": record.stdout,
                "stderr": record.stderr,
                "stdout_truncated": record.stdout_truncated,
                "stderr_truncated": record.stderr_truncated,
                "verified": record.ok,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return record


def is_verified(accept: AcceptRecord | None) -> bool:
    """True only when an acceptance command ran and exited 0.

    When no command was given, `accept` is `None` and this is false.
    Silence must never read as green.
    """
    return accept is not None and accept.ok


def cold_result_warning(
    summary: ArtifactSummary, *, lane_reported_success: bool
) -> bool:
    """Warn when the Artifact is empty but the Lane reported success.

    That combination usually means a Cold Result: a Lane that returned
    fast with no tool use. Return the signal; do not print it here.
    """
    return summary.empty and lane_reported_success
