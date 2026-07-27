"""Launch a Lane.

This module assembles a Lane's environment, builds its command line, and
starts it through the `Host` port. It never imports `subprocess`, `time`
or `random`; `tests/test_host_seam.py` enforces that rule. See ADR 0003
and ADR 0005, and the spec section "Launch".

Warning: a Lane runs with `--no-session-persistence`. Its transcript
never joins the shared Profile, but its process still holds the
Profile's credential in its environment for the life of the call.

Warning: the assembled environment must never hold
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` without `DISABLE_COMPACT`. Selection
guarantees the pair moves together, but a Profile `.env` is operator
text. It can set the override alone. This module checks the pair again
and drops a lone override, so the silent no-op ADR 0005 describes can
never reach a spawned Lane.

Warning: `--permission-mode bypassPermissions` runs a Lane with every
permission check bypassed. Pass it only for a Profile and a `cwd` you
trust.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from lane.config import Profile
from lane.host import Captured, Host
from lane.runs import Run
from lane.selection import Candidate

# The width pair from ADR 0005. The override is silent without its partner.
_DISABLE_COMPACT = "DISABLE_COMPACT"
_MAX_CONTEXT_TOKENS = "CLAUDE_CODE_MAX_CONTEXT_TOKENS"

# The short block appended to a Briefing that names an acceptance command.
# Kept short and clearly separated, so the Lane sees one source of truth
# for what it is judged on.
_ACCEPT_HEADER = "\n\n---\nAcceptance command:\n\n    "


@dataclass(frozen=True)
class Launch:
    """What one launch of a Lane did.

    Holds no credential and no environment. `repr` of this dataclass is
    safe to log.
    """

    attempt: int
    alias: str
    cmd: tuple[str, ...]
    pid: int | None
    width_applied: bool
    # True when a Profile `.env` set the context override with no partner.
    # The variable was dropped, so report it rather than correct in silence.
    dropped_lone_override: bool = False


def parse_dotenv(text: str) -> dict[str, str]:
    """Parse a `.env` file's text into a name-to-value mapping.

    Support `KEY=value`, `export KEY=value`, `#`-led comments and blank
    lines. A double-quoted value expands `\\n`, `\\r`, `\\t`, `\\"` and
    `\\\\`. A single-quoted value is literal; nothing inside it expands.
    Strip a trailing inline comment after an unquoted value, and after a
    closing quote. Do not expand `${VAR}`; this is a secrets loader, not
    a full dotenv implementation. An unterminated quote keeps the raw
    text after the `=`, comment stripping included.
    """
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, _, rest = line.partition("=")
        key = key.strip()
        if not key:
            continue
        result[key] = _parse_value(rest)
    return result


def _parse_value(rest: str) -> str:
    """Parse the right-hand side of one `KEY=` line."""
    if rest.startswith('"'):
        return _parse_double_quoted(rest)
    if rest.startswith("'"):
        return _parse_single_quoted(rest)
    return _strip_inline_comment(rest).strip()


def _parse_double_quoted(rest: str) -> str:
    """Parse a double-quoted value, expanding escapes inside the quotes.

    Return the raw text, unexpanded, when the closing quote is missing.
    """
    body = rest[1:]
    out: list[str] = []
    i = 0
    closed = False
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            out.append(char)
            i += 1
            continue
        if char == '"':
            closed = True
            i += 1
            break
        out.append(char)
        i += 1
    if not closed:
        return rest
    return "".join(out)


def _parse_single_quoted(rest: str) -> str:
    """Parse a single-quoted value. Nothing inside it expands.

    Return the raw text, unexpanded, when the closing quote is missing.
    """
    body = rest[1:]
    end = body.find("'")
    if end == -1:
        return rest
    return body[:end]


def _strip_inline_comment(value: str) -> str:
    """Drop a trailing ` # ...` comment from an unquoted value."""
    idx = value.find("#")
    if idx == -1:
        return value
    return value[:idx]


def _drop_lone_override(env: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Drop `CLAUDE_CODE_MAX_CONTEXT_TOKENS` when its partner is absent.

    Return the corrected environment and whether a drop happened. See the
    module warning: a Profile `.env` can set the override alone, which
    ADR 0005 documents as a silent no-op.
    """
    if _MAX_CONTEXT_TOKENS in env and _DISABLE_COMPACT not in env:
        corrected = dict(env)
        del corrected[_MAX_CONTEXT_TOKENS]
        return corrected, True
    return env, False


def assemble_env(
    profile: Profile,
    candidate: Candidate,
    *,
    process_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a Lane's environment. Last source wins.

    Order: the current process environment, then the Profile's `.env`,
    then `CLAUDE_CONFIG_DIR` at the Profile's path, then the Candidate's
    environment (the width variables, when they apply). Read `os.environ`
    when `process_env` is not given; pass a dict in a test.
    """
    base = dict(process_env) if process_env is not None else dict(os.environ)
    env_path = profile.path / ".env"
    if env_path.exists():
        base.update(parse_dotenv(env_path.read_text(encoding="utf-8")))
    base["CLAUDE_CONFIG_DIR"] = str(profile.path)
    base.update(candidate.env)
    corrected, _dropped = _drop_lone_override(base)
    return corrected


def assemble_env_checked(
    profile: Profile,
    candidate: Candidate,
    *,
    process_env: dict[str, str] | None = None,
) -> tuple[dict[str, str], bool]:
    """Build a Lane's environment, and report a dropped lone override.

    Warning: a Profile `.env` that sets `CLAUDE_CODE_MAX_CONTEXT_TOKENS`
    without `DISABLE_COMPACT` gets no wider window. The variable is dropped
    here. Report the drop, because a silent correction leaves the operator
    believing a width they never had.
    """
    base = dict(process_env) if process_env is not None else dict(os.environ)
    env_path = profile.path / ".env"
    if env_path.exists():
        base.update(parse_dotenv(env_path.read_text(encoding="utf-8")))
    base["CLAUDE_CONFIG_DIR"] = str(profile.path)
    base.update(candidate.env)
    return _drop_lone_override(base)


def build_command(
    *,
    alias: str,
    permission_mode: str,
    cwd: Path,
) -> list[str]:
    """Build the `claude -p` argument list. The Briefing never appears here.

    Whether `bypassPermissions` also needs
    `--dangerously-skip-permissions`: `claude --help` lists
    `--permission-mode <mode>` with `bypassPermissions` as one choice, and
    lists `--dangerously-skip-permissions` as a separate, independent
    flag. Nothing in the help text ties the two together, so this
    function adds no extra flag for `bypassPermissions`.
    """
    return [
        "claude",
        "-p",
        "--output-format",
        "json",
        "--model",
        alias,
        "--permission-mode",
        permission_mode,
        "--add-dir",
        str(cwd),
        "--no-session-persistence",
    ]


def with_acceptance(briefing: str, accept_cmd: str | None) -> str:
    """Append the acceptance command to a Briefing, when one is given.

    One source of truth: the Lane reads the same command the Run will
    later re-run to judge the Artifact.
    """
    if not accept_cmd:
        return briefing
    return briefing + _ACCEPT_HEADER + accept_cmd + "\n"


def launch_detached(
    host: Host,
    *,
    run: Run,
    attempt: int,
    profile: Profile,
    candidate: Candidate,
    permission_mode: str,
    briefing: str,
    accept_cmd: str | None = None,
    process_env: dict[str, str] | None = None,
) -> Launch:
    """Start a Lane detached and return immediately with its pid.

    Write the child's stdout to `run.attempt_json_path(attempt)` and its
    stderr to `run.attempt_log_path(attempt)`. The caller stays free while
    the Run directory fills.
    """
    env, dropped = assemble_env_checked(
        profile, candidate, process_env=process_env
    )
    cmd = build_command(
        alias=candidate.alias, permission_mode=permission_mode, cwd=run.cwd
    )
    stdin = with_acceptance(briefing, accept_cmd)
    pid = host.spawn_detached(
        cmd,
        env=env,
        cwd=run.cwd,
        stdin=stdin,
        stdout_path=run.attempt_json_path(attempt),
        stderr_path=run.attempt_log_path(attempt),
    )
    return Launch(
        attempt=attempt,
        alias=candidate.alias,
        cmd=tuple(cmd),
        pid=pid,
        width_applied=bool(candidate.env),
        dropped_lone_override=dropped,
    )


def launch_and_wait(
    host: Host,
    *,
    run: Run,
    attempt: int,
    profile: Profile,
    candidate: Candidate,
    permission_mode: str,
    briefing: str,
    accept_cmd: str | None = None,
    process_env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> tuple[Launch, Captured]:
    """Run a Lane to completion and return the Launch and its Captured output.

    Write the same two files a detached launch would write, so a Run
    directory looks the same either way.
    """
    env, dropped = assemble_env_checked(
        profile, candidate, process_env=process_env
    )
    cmd = build_command(
        alias=candidate.alias, permission_mode=permission_mode, cwd=run.cwd
    )
    stdin = with_acceptance(briefing, accept_cmd)
    captured = host.capture(cmd, env=env, cwd=run.cwd, stdin=stdin, timeout=timeout)
    run.attempt_json_path(attempt).write_text(captured.stdout, encoding="utf-8")
    run.attempt_log_path(attempt).write_text(captured.stderr, encoding="utf-8")
    launch = Launch(
        attempt=attempt,
        alias=candidate.alias,
        cmd=tuple(cmd),
        pid=None,
        width_applied=bool(candidate.env),
        dropped_lone_override=dropped,
    )
    return launch, captured
