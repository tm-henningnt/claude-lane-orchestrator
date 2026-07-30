"""The Role Map, the Profile registry and the unknown-Role message."""

from __future__ import annotations

from pathlib import Path

import pytest

from lane import config
from lane.cli import main
from lane.config import ConfigError, load_roles
from tests.conftest import FakeHost


def test_the_example_roles_load(config_dir: Path) -> None:
    """The contents of the shipped example, which other tests depend on.

    This pins one document, never the domain. The operator declares the set
    and `lane` validates no Role name; see ADR 0010. So a Role added here is
    an edit to an example, and never a change to what a Role may be called.
    """
    roles = config.load_roles(config_dir / "roles.toml")
    assert sorted(roles) == [
        "analyst",
        "bulk",
        "implementer",
        "planner",
        "reviewer",
        "visual-reviewer",
    ]


def test_a_single_pass_role_says_so(config_dir: Path) -> None:
    roles = config.load_roles(config_dir / "roles.toml")
    assert roles["planner"].single_pass is True
    assert roles["implementer"].single_pass is False


def test_a_role_reasons_across_many_turns(config_dir: Path) -> None:
    """ADR 0010. `axis` and `single_pass` are independent fields.

    A consuming project read one reasoning Role, saw `single_pass = true` on
    it, and reported that reasoning work across many turns was inexpressible.
    `analyst` is the example that says otherwise.
    """
    roles = config.load_roles(config_dir / "roles.toml")
    assert roles["analyst"].axis == "reasoning"
    assert roles["analyst"].single_pass is False


def test_a_role_carries_the_capability_its_work_needs(config_dir: Path) -> None:
    """ADR 0010. An invariant of the work rides on the Role, not on a flag."""
    roles = config.load_roles(config_dir / "roles.toml")
    assert roles["visual-reviewer"].requires_capabilities == ("vision",)


def test_a_role_names_no_model(config_dir: Path) -> None:
    """ADR 0001. A Role that named a model could go stale.

    Comments may discuss models; the declarations may not name one.
    """
    lines = (config_dir / "roles.toml").read_text(encoding="utf-8").splitlines()
    declarations = "\n".join(
        # Strip first, then test. A nested table is indented, so its comments are
        # indented too, and an unstripped test would read them as declarations.
        line
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    )
    allowed = {
        "axis",
        "needs_width",
        "min_context",
        "single_pass",
        "prefer",
        "cost_bases",
        "exclude_allowances",
        "allowance_caps",
        "requires_capabilities",
        "max_concurrency",
        "max_attempts",
        "window",
    }
    for line in declarations.splitlines():
        if "=" in line:
            assert line.split("=")[0].strip() in allowed, f"unexpected key: {line}"
    for forbidden in ("alias", "provider", "context_tokens", "claude-"):
        assert forbidden not in declarations


def test_an_unknown_role_names_the_known_ones(config_dir: Path) -> None:
    roles = config.load_roles(config_dir / "roles.toml")
    with pytest.raises(config.UnknownRole) as caught:
        config.resolve_role(roles, "planer")
    message = str(caught.value)
    assert "planer" in message
    for name in ("planner", "implementer", "reviewer", "bulk"):
        assert name in message


def test_overrides_beat_the_role_map(config_dir: Path) -> None:
    role = config.resolve_role(
        config.load_roles(config_dir / "roles.toml"), "implementer"
    )
    changed = role.overridden(axis="reasoning", needs_width=True, min_context=1)
    assert (changed.axis, changed.needs_width, changed.min_context) == (
        "reasoning",
        True,
        1,
    )
    assert changed.single_pass is False, "an override must not flip single_pass"


def test_an_absent_override_keeps_the_role_value(config_dir: Path) -> None:
    role = config.resolve_role(
        config.load_roles(config_dir / "roles.toml"), "planner"
    )
    assert role.overridden().single_pass is True
    assert role.overridden(needs_width=True).needs_width is True


def test_a_bad_axis_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "roles.toml"
    bad.write_text('[roles.x]\naxis = "vibes"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError, match="axis"):
        config.load_roles(bad)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError, match="no such configuration file"):
        config.load_roles(tmp_path / "absent.toml")


def test_one_profile_needs_no_naming(config_dir: Path) -> None:
    profiles = config.load_profiles(config_dir / "profiles.toml")
    assert config.resolve_profile(profiles, None).name == "proxy"


def test_two_profiles_require_naming(tmp_path: Path) -> None:
    path = tmp_path / "profiles.toml"
    path.write_text(
        '[profiles.a]\npath = "/tmp/a"\n[profiles.b]\npath = "/tmp/b"\n',
        encoding="utf-8",
    )
    profiles = config.load_profiles(path)
    with pytest.raises(config.ConfigError, match="--profile is required"):
        config.resolve_profile(profiles, None)


def test_roles_command_prints_the_map(
    config_dir: Path, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--roles", str(config_dir / "roles.toml"), "roles"], host=host)
    assert code == 0
    printed = capsys.readouterr().out
    assert "planner" in printed and "reasoning" in printed


def test_dispatch_with_an_unknown_role_exits_non_zero(
    config_dir: Path, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "--roles",
            str(config_dir / "roles.toml"),
            "dispatch",
            "--role",
            "nosuchrole",
            "--brief",
            "/dev/null",
        ],
        host=host,
    )
    assert code != 0
    assert "nosuchrole" in capsys.readouterr().err


def test_no_seeded_role_requires_width(config_dir: Path) -> None:
    """ADR 0005, amendment 2. Width costs reach and buys only latency.

    A task built to need a whole 336,000-token file at once succeeded at
    200,000 tokens every time, because a file can be read again. Requiring
    width discards most callable Routes for no gain in capability.

    Set `needs_width` only when the input cannot be read again. If you change
    this test, say in the commit why the measurement no longer holds.
    """
    roles = config.load_roles(config_dir / "roles.toml")
    demanding = [name for name, role in roles.items() if role.needs_width]
    assert demanding == [], (
        f"these Roles require width: {demanding}. Width is a latency lever,"
        " not a capability lever, for work that reads files."
    )


# --- the allowance guard --------------------------------------------------


def test_a_role_reads_its_allowance_guard(tmp_path: Path) -> None:
    path = tmp_path / "roles.toml"
    path.write_text(
        """
[roles.bulk]
axis = "coding"
exclude_allowances = ["a-fair-use-host"]
requires_capabilities = ["tool_use", "vision"]

  [roles.bulk.allowance_caps.a-seat]
  max_concurrency = 2
  max_attempts = 40
  window = "24h"
""",
        encoding="utf-8",
    )
    role = load_roles(path)["bulk"]
    assert role.exclude_allowances == ("a-fair-use-host",)
    assert role.requires_capabilities == ("tool_use", "vision")
    cap = role.cap_for("a-seat")
    assert cap is not None
    assert cap.max_concurrency == 2
    assert cap.max_attempts == 40
    assert cap.window == "24h"
    assert cap.window_seconds == 86_400.0
    assert role.cap_for("another-seat") is None


def test_an_attempt_cap_without_a_window_is_refused(tmp_path: Path) -> None:
    """A count with no window never clears, so it would refuse forever.

    That reads as a broken tool rather than a reached cap, so it is refused at
    load time instead.
    """
    path = tmp_path / "roles.toml"
    path.write_text(
        """
[roles.bulk]
axis = "coding"

  [roles.bulk.allowance_caps.a-seat]
  max_attempts = 40
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="window"):
        load_roles(path)


def test_a_zero_cap_is_refused_and_points_at_exclusion(tmp_path: Path) -> None:
    path = tmp_path / "roles.toml"
    path.write_text(
        """
[roles.bulk]
axis = "coding"

  [roles.bulk.allowance_caps.a-seat]
  max_concurrency = 0
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="positive integer"):
        load_roles(path)


def test_a_role_declaring_no_allowance_guard_has_none(config_dir: Path) -> None:
    """The default must stay unchanged. A guard is opt-in, never inherited."""
    role = load_roles(config_dir / "roles.toml")["implementer"]
    assert role.exclude_allowances == ()
    assert role.allowance_caps == ()
    assert role.requires_capabilities == ()
