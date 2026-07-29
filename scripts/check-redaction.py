#!/usr/bin/env python3
"""Refuse a commit that names a provider, an Alias or a price.

This repository becomes public. An Alias names a subscription, so AGENTS.md
forbids one in a committed file. That rule was broken twice by hand in one
session, and a reviewer caught it rather than a test. This script is the
check that AGENTS.md rule needs.

It reads the staged content, not the working tree, so it sees what the commit
would actually publish.

AGENTS.md states two narrow exceptions, and this script honours both:

- The four harness tier names, where the harness itself is the subject.
- The number 200000, the harness's default context budget.

Run it by hand at any time:

    python3 scripts/check-redaction.py

Exit code 0 means clean. Exit code 1 names every finding.
"""

from __future__ import annotations

import re
import subprocess
import sys

# Files that may hold real identifiers. `.scratch/` is gitignored, so it never
# reaches a commit; it is listed for the manual run over a working tree.
#
# This script is exempt because it states the patterns it searches for. Its test
# is exempt for the same reason: a test that proves a real identifier is refused
# must hold that identifier. The alternative is to build each one by
# concatenation, which hides from a reader what the test actually asserts.
#
# Warning: keep this list to files whose whole purpose is to name the forbidden
# shapes. Every other test writes the shape, for example `<seat-tier>`.
EXEMPT_PREFIXES = (
    ".scratch/",
    "scripts/check-redaction.py",
    "tests/test_redaction.py",
)

# A provider or vendor whose name would disclose a subscription. Extend this
# list when the proxy serves a new one.
PROVIDERS = (
    "opencode",
    "openrouter",
    "cline",
    "qwen",
    "alibaba",
    "moonshot",
    "kimi",
    "glm",
    "deepseek",
    "nemotron",
    "grok",
    "gemini",
    "mimo",
    "hunyuan",
    "chatgpt",
    "groq",
    "cerebras",
    # Added 2026-07-28, when the operator added a private inference host and the
    # proxy began serving three further vendors. The list had none of them, so a
    # document naming the private host would have committed cleanly into a
    # public repository. Re-read this list whenever `lane profiles` or Guidance
    # names a provider it did not name before.
    "gdm",
    "minimax",
    "poolside",
)

# An Alias this proxy serves looks like `claude-<provider>-<model>`.
#
# A redacted Alias is not a leak. Three redacted forms exist and all are safe:
# the angle-bracket shape `claude-<provider>-<model>`, and the placeholder
# vocabulary the test fixtures use, `provider-<letter>` and `model-<tag>-<n>`.
#
# Warning: an incremental commit rarely restages a fixture, so this exemption
# only shows its worth on a full-tree scan. Check the whole tree after a
# history rewrite.
REDACTED_MARKERS = ("<", "provider-", "model-")

ALIAS_PATTERN = re.compile(r"claude-[a-z0-9]+(?:-[a-z0-9.]+){2,}", re.I)

# The four names the harness accepts. AGENTS.md permits a bare one where the
# harness itself is the subject. It permits no model id built from one.
HARNESS_TIERS = ("opus", "sonnet", "haiku", "fable")

# A model id is a harness tier name plus a version, such as `claude-<tier>-<n>`.
#
# The Alias pattern above cannot catch one. It needs two suffix groups, and a
# model id has one, so `claude-<tier>-<n>` passed. Two real model ids reached a
# staged file that way, while a three-part version was refused. The rule was
# inconsistent rather than lenient.
#
# Widening the Alias pattern to one suffix group is not the fix. This project is
# named `claude-lane-orchestrator`, which also holds one suffix group, and four
# committed files name it. So anchor on the four tier names instead.
MODEL_ID_PATTERN = re.compile(
    r"claude-(?:" + "|".join(HARNESS_TIERS) + r")-\d[a-z0-9.-]*",
    re.I,
)

# A seat label names a subscription tier, not a model. The Alias pattern above
# needs two suffix groups, so a seat label with one suffix group passes it. A
# label of the shape `claude-max-5x` has one suffix group and is the gap this
# pattern closes.
#
# This pattern covers one shape only: `<vendor>-max-<n>x`, the tier name a
# proxy profile assigns to a seat. It does not cover `<vendor>-plus`. A real
# `-plus` seat label is always a vendor name plus a suffix, and PROVIDER_PATTERN
# below already refuses every vendor name. Anchoring `-plus` here too would
# only duplicate that check, at the cost of matching ordinary English: an
# unanchored `-plus` branch also refused `cost-plus`, plain prose this
# repository writes often, since it discusses Cost Basis.
#
# The placeholder `<seat-tier>` must still pass. It carries no vendor name and
# no digit, so the pattern below does not match it.
SEAT_PATTERN = re.compile(
    r"(?<![a-z0-9-])[a-z][a-z0-9]*-max-\d+x(?![a-z0-9-])", re.I
)

# Warning: a provider name must not match inside an English word.
#
# Plain substring matching refused a commit on 2026-07-28 because the word
# "declined" contains "cline". A false positive here is not harmless: it blocks
# a commit with a message that says the author leaked a subscription, so the
# author learns to distrust the check or to reword honest prose around it.
#
# `(?<![a-z])` is the fix, and the looser half of a word boundary is deliberate.
# A trailing `\b` would break the case this exists for: in `qwen3.7-max` the
# provider is followed by a digit, so `\bqwen\b` never matches. Anchoring only
# the front keeps `claude-<provider>-<model>` and `<provider><version>` caught,
# and lets an English word ending in a provider name through.
PROVIDER_PATTERN = re.compile(
    "|".join(f"(?<![a-z]){name}" for name in PROVIDERS), re.I
)

# A price in the shape Guidance reports. ADR 0001 forbids one here.
PRICE_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:usd|dollars?)\s*(?:per|/)\s*1m", re.I)


def staged_files() -> list[str]:
    done = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in done.stdout.splitlines() if line.strip()]


def staged_content(path: str) -> str:
    """Read a staged file as text. Return empty for anything that is not text.

    Warning: read bytes and decode here, never `text=True`. A binary file raises
    `UnicodeDecodeError` inside `subprocess`, which crashes this script, and the
    hook reads any non-zero exit as a leak. So one stray `.DS_Store` would block
    every commit with a message about publishing an identifier.

    A failed decode is the general test for binary. It is better than a list of
    extensions, which only covers the binaries someone thought of.
    """
    done = subprocess.run(
        ["git", "show", f":{path}"], capture_output=True, check=False
    )
    if done.returncode != 0:
        return ""
    try:
        return done.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _is_redacted(match_text: str) -> bool:
    """Whether a matched string is already a placeholder, not a real one."""
    return any(marker in match_text.lower() for marker in REDACTED_MARKERS)


def findings_in(path: str, body: str) -> list[str]:
    found: list[str] = []
    for number, line in enumerate(body.splitlines(), start=1):
        for pattern, label in (
            (ALIAS_PATTERN, "a real Alias"),
            (MODEL_ID_PATTERN, "a model id"),
            (PROVIDER_PATTERN, "a provider name"),
            (SEAT_PATTERN, "a seat label"),
            (PRICE_PATTERN, "a price"),
        ):
            match = pattern.search(line)
            if match is None:
                continue
            if pattern in (
                ALIAS_PATTERN,
                MODEL_ID_PATTERN,
                SEAT_PATTERN,
            ) and _is_redacted(match.group(0)):
                continue
            found.append(
                f"{path}:{number} holds {label}: {match.group(0)!r}\n"
                f"    {line.strip()[:100]}"
            )
            break
    return found


def main() -> int:
    paths = [
        path
        for path in staged_files()
        if not path.startswith(EXEMPT_PREFIXES)
    ]
    findings: list[str] = []
    for path in paths:
        findings.extend(findings_in(path, staged_content(path)))

    if not findings:
        return 0

    print("This commit would publish an identifier AGENTS.md forbids.\n")
    for finding in findings:
        print(f"  {finding}")
    print(
        "\nAn Alias names a subscription, and this repository becomes public."
        "\nWrite the shape instead, for example `claude-<provider>-<model>`."
        "\nSee AGENTS.md, 'Never state a model here', for the two exceptions."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
