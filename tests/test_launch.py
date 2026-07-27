"""Tests for `lane.launch`."""

from __future__ import annotations

from pathlib import Path

from lane.config import Profile
from lane.guidance import Route
from lane.launch import (
    assemble_env_checked,
    Launch,
    assemble_env,
    build_command,
    launch_and_wait,
    launch_detached,
    parse_dotenv,
    with_acceptance,
)
from lane.runs import Run, create_run
from lane.selection import Candidate
from tests.conftest import FakeHost

FAKE_TOKEN = "sk-ant-fake-0000000000000000000000000000"


def _route() -> Route:
    return Route(
        alias="alias-a",
        wide_alias=None,
        context_tokens=None,
        callable_now=True,
        available=True,
        cost_basis="flat_rate",
        entitlement="ok",
        provider_id="p1",
        offering_id="o1",
        canonical_model_id="vendor/model",
        display_name="Model",
        score=None,
        reason=None,
        refills_at=None,
    )


def _candidate(env: dict[str, str] | None = None) -> Candidate:
    return Candidate(
        route=_route(), alias="claude-provider-model", env=env or {}, window=200_000
    )


def _profile(tmp_path: Path, env_text: str | None = None) -> Profile:
    path = tmp_path / "profile"
    path.mkdir()
    if env_text is not None:
        (path / ".env").write_text(env_text, encoding="utf-8")
    return Profile(name="proxy", path=path)


def _run(host: FakeHost, tmp_path: Path) -> Run:
    return create_run(
        host,
        role="implementer",
        cwd=tmp_path,
        profile="proxy",
        briefing="do the thing",
        options={},
        state_root=tmp_path / "state",
    )


# --- dotenv parser --------------------------------------------------------


def test_dotenv_plain_and_export() -> None:
    text = "KEY=value\nexport OTHER=value2\n"
    assert parse_dotenv(text) == {"KEY": "value", "OTHER": "value2"}


def test_dotenv_comments_and_blanks() -> None:
    text = "\n# a comment\nKEY=value\n\n"
    assert parse_dotenv(text) == {"KEY": "value"}


def test_dotenv_double_quotes_expand_escapes() -> None:
    text = r'KEY="line1\nline2\t\"quoted\"\\end"' + "\n"
    assert parse_dotenv(text)["KEY"] == 'line1\nline2\t"quoted"\\end'


def test_dotenv_single_quotes_are_literal() -> None:
    text = r"KEY='raw\nvalue'" + "\n"
    assert parse_dotenv(text)["KEY"] == r"raw\nvalue"


def test_dotenv_inline_comment_after_unquoted_value() -> None:
    text = "KEY=value # a comment\n"
    assert parse_dotenv(text)["KEY"] == "value"


def test_dotenv_inline_comment_after_closing_quote() -> None:
    text = 'KEY="value" # trailing\n'
    assert parse_dotenv(text)["KEY"] == "value"


def test_dotenv_unterminated_double_quote_keeps_raw_text() -> None:
    text = 'KEY="unterminated\n'
    assert parse_dotenv(text)["KEY"] == '"unterminated'


def test_dotenv_unterminated_single_quote_keeps_raw_text() -> None:
    text = "KEY='unterminated\n"
    assert parse_dotenv(text)["KEY"] == "'unterminated"


def test_dotenv_does_not_expand_var_interpolation() -> None:
    text = 'KEY="${OTHER}"\n'
    assert parse_dotenv(text)["KEY"] == "${OTHER}"

    text2 = "KEY=${OTHER}\n"
    assert parse_dotenv(text2)["KEY"] == "${OTHER}"


# --- environment assembly -------------------------------------------------


def test_env_precedence_profile_beats_process(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "SHARED=from-profile\n")
    candidate = _candidate()
    env = assemble_env(profile, candidate, process_env={"SHARED": "from-process"})
    assert env["SHARED"] == "from-profile"


def test_env_precedence_candidate_beats_profile(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "SHARED=from-profile\n")
    candidate = _candidate(env={"SHARED": "from-candidate"})
    env = assemble_env(profile, candidate, process_env={"SHARED": "from-process"})
    assert env["SHARED"] == "from-candidate"


def test_env_sets_claude_config_dir(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    candidate = _candidate()
    env = assemble_env(profile, candidate, process_env={})
    assert env["CLAUDE_CONFIG_DIR"] == str(profile.path)


def test_env_never_holds_lone_override_from_candidate(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    candidate = _candidate(
        env={"DISABLE_COMPACT": "1", "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "500000"}
    )
    env = assemble_env(profile, candidate, process_env={})
    assert env["DISABLE_COMPACT"] == "1"
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "500000"


def test_env_drops_lone_override_set_by_profile_env(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "CLAUDE_CODE_MAX_CONTEXT_TOKENS=500000\n")
    candidate = _candidate()
    env = assemble_env(profile, candidate, process_env={})
    assert "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in env
    assert "DISABLE_COMPACT" not in env


# --- command ---------------------------------------------------------------


def test_build_command_holds_required_flags(tmp_path: Path) -> None:
    cmd = build_command(
        alias="claude-provider-model", permission_mode="acceptEdits", cwd=tmp_path
    )
    assert "claude-provider-model" in cmd
    assert "acceptEdits" in cmd
    assert "--add-dir" in cmd
    assert str(tmp_path) in cmd
    assert "--output-format" in cmd and "json" in cmd
    assert "--no-session-persistence" in cmd


def test_briefing_never_appears_in_the_argument_list(tmp_path: Path) -> None:
    cmd = build_command(
        alias="claude-provider-model", permission_mode="acceptEdits", cwd=tmp_path
    )
    briefing = "a very private briefing with secrets inside it"
    assert all(briefing not in arg for arg in cmd)


def test_acceptance_command_appears_in_briefing_sent_to_lane() -> None:
    briefing = with_acceptance("do the thing", "pytest -q")
    assert "pytest -q" in briefing
    assert briefing.startswith("do the thing")


def test_no_acceptance_command_leaves_briefing_unchanged() -> None:
    assert with_acceptance("do the thing", None) == "do the thing"


# --- launches ----------------------------------------------------------------


def test_detached_launch_returns_pid_and_writes_files(tmp_path: Path) -> None:
    host = FakeHost()
    host.on_spawn("claude", '{"is_error": false}')
    profile = _profile(tmp_path)
    run = _run(host, tmp_path)
    launch = launch_detached(
        host,
        run=run,
        attempt=1,
        profile=profile,
        candidate=_candidate(),
        permission_mode="acceptEdits",
        briefing="do the thing",
        process_env={},
    )
    assert isinstance(launch.pid, int)
    assert run.attempt_json_path(1).read_text() == '{"is_error": false}'
    assert run.attempt_log_path(1).exists()


def test_wait_launch_returns_captured_output(tmp_path: Path) -> None:
    host = FakeHost()
    host.on_ok("claude", '{"is_error": false, "result": "done"}')
    profile = _profile(tmp_path)
    run = _run(host, tmp_path)
    launch, captured = launch_and_wait(
        host,
        run=run,
        attempt=1,
        profile=profile,
        candidate=_candidate(),
        permission_mode="acceptEdits",
        briefing="do the thing",
        process_env={},
    )
    assert captured.ok
    assert "done" in captured.stdout
    assert launch.pid is None
    assert run.attempt_json_path(1).read_text() == captured.stdout


def test_briefing_goes_on_stdin_not_in_argv(tmp_path: Path) -> None:
    host = FakeHost()
    host.on_spawn("claude", "{}")
    profile = _profile(tmp_path)
    run = _run(host, tmp_path)
    briefing = "a very private briefing with a secret token inside"
    launch_detached(
        host,
        run=run,
        attempt=1,
        profile=profile,
        candidate=_candidate(),
        permission_mode="acceptEdits",
        briefing=briefing,
        process_env={},
    )
    record = host.last_spawn()
    assert briefing in record.stdin
    assert all(briefing not in part for part in record.cmd)


def test_no_credential_leaks_into_launch_repr_or_log(tmp_path: Path) -> None:
    host = FakeHost()
    host.on_spawn("claude", "{}")
    profile = _profile(tmp_path, f'ANTHROPIC_API_KEY="{FAKE_TOKEN}"\n')
    run = _run(host, tmp_path)
    launch = launch_detached(
        host,
        run=run,
        attempt=1,
        profile=profile,
        candidate=_candidate(),
        permission_mode="acceptEdits",
        briefing="do the thing",
        process_env={},
    )
    assert FAKE_TOKEN not in repr(launch)
    assert FAKE_TOKEN not in str(launch.cmd)
    assert FAKE_TOKEN not in run.attempt_log_path(1).read_text()
    assert FAKE_TOKEN not in run.attempt_json_path(1).read_text()


def test_launch_dataclass_is_frozen() -> None:
    launch = Launch(
        attempt=1, alias="a", cmd=("claude",), pid=None, width_applied=False
    )
    try:
        launch.pid = 5  # type: ignore[misc]
    except Exception:
        pass
    else:
        raise AssertionError("Launch must be frozen")


def test_a_lone_override_from_the_profile_is_reported_not_only_dropped(
    tmp_path: Path, host: FakeHost
) -> None:
    """A silent correction leaves the operator believing a width they lack.

    ADR 0005: the context override alone does nothing. Dropping it is
    correct. Dropping it quietly is not.
    """
    profile = _profile(tmp_path, 'CLAUDE_CODE_MAX_CONTEXT_TOKENS="500000"\n')
    candidate = _candidate()

    env, dropped = assemble_env_checked(
        profile, candidate, process_env={}
    )
    assert dropped is True
    assert "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in env

    run = _run(host, tmp_path)
    result = launch_detached(
        host,
        run=run,
        attempt=1,
        profile=profile,
        candidate=candidate,
        permission_mode="bypassPermissions",
        briefing="do the thing",
        process_env={},
    )
    assert result.dropped_lone_override is True
