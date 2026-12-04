# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Black-box characterization of visible-thread identification — agent-cycle project

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, cast

import pytest

from .conftest import PYTHON, ROOT, IsolatedEnvironment
from .rollout import (
    CLI_VERSION,
    composer,
    session_meta,
    task_complete,
    task_started,
    thread_settings_applied,
    turn_context,
    turn_context_0164,
    write_records,
)
from .test_queue import SENTINEL, STOPPING_KEYS

if TYPE_CHECKING:
    from pathlib import Path

IDENTIFIER = ROOT / "bin" / "codex-identify-thread.py"
SINCE = "2039-01-01T00:00:00+00:00"
NEW_CLI_VERSION = "0.164.0-alpha.11.1"
OLD_MODEL = "synthetic-model-before"
NEW_MODEL = "synthetic-model-after"


def valid_records(
    *, thread_id: str, cwd: Path, sentinel: str = SENTINEL, cli_version: str = CLI_VERSION
) -> list[dict[str, object]]:
    """Build one complete candidate rollout."""
    return [
        session_meta(thread_id=thread_id, cwd=cwd, cli_version=cli_version),
        turn_context(cwd=cwd),
        task_started("turn-initial"),
        composer("turn-initial", sentinel),
        task_complete("turn-initial"),
    ]


def valid_records_0164(*, thread_id: str, cwd: Path, sentinel: str = SENTINEL) -> list[dict[str, object]]:
    """Build one complete candidate with the Codex CLI 0.164 profile shape."""
    return [
        session_meta(thread_id=thread_id, cwd=cwd),
        task_started("turn-initial"),
        turn_context_0164(cwd=cwd),
        composer("turn-initial", sentinel),
        thread_settings_applied(cwd=cwd),
        task_complete("turn-initial"),
    ]


def make_old_log(tmp_path: Path, cwd: Path) -> Path:
    """Write the valid reference profile used by identifier tests."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, valid_records(thread_id="thread-old", cwd=cwd, sentinel="old sentinel"))
    return old_log


def candidate_path(isolated_env: IsolatedEnvironment, name: str = "candidate") -> Path:
    """Return a generated path in the isolated discovery tree."""
    path = isolated_env.home / ".codex" / "sessions" / "generated" / f"rollout-{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def run_identifier(
    isolated_env: IsolatedEnvironment,
    *arguments: str | Path,
) -> tuple[int, str, str]:
    """Run the identifier under the mandatory isolated environment."""
    result = isolated_env.run([PYTHON, "-I", IDENTIFIER, *arguments])
    return result.returncode, result.stdout, result.stderr


def test_argument_errors(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Missing arguments and a naive SINCE value are one-line usage errors."""
    code, stdout, stderr = run_identifier(isolated_env)
    assert code == 2
    assert stdout == ""
    assert stderr.startswith("codex-identify-thread: usage error:")
    assert stderr.count("\n") == 1

    old_log = make_old_log(tmp_path, isolated_env.repo)
    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, "2039-01-01T00:00:00", old_log)
    assert code == 2
    assert stdout == ""
    assert "SINCE_ISO needs a time-zone offset" in stderr
    assert stderr.count("\n") == 1


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param((SENTINEL, "not-a-time", "old", "--write"), id="invalid-since"),
        pytest.param((SENTINEL, SINCE, "old", "--wirte"), id="unknown-option"),
        pytest.param((SENTINEL, SINCE, "old", "extra"), id="extra-operand"),
        pytest.param((SENTINEL, SINCE, "old", "--write", "--write"), id="duplicate-write"),
        pytest.param(
            (SENTINEL, SINCE, "old", "--accept-cli-version"),
            id="missing-accepted-version",
        ),
    ],
)
def test_malformed_command_line_is_refused_before_discovery(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    arguments: tuple[str, ...],
) -> None:
    """Every malformed command line stops before rollout discovery or writing."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    resolved = tuple(str(old_log) if argument == "old" else argument for argument in arguments)
    write_records(candidate_path(isolated_env), valid_records(thread_id="thread-new", cwd=isolated_env.repo))

    code, stdout, stderr = run_identifier(isolated_env, *resolved)

    assert code == 2
    assert stdout == ""
    assert stderr.startswith("codex-identify-thread: usage error:")
    assert stderr.count("\n") == 1
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_options_are_accepted_before_operands(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Both options retain their meaning when they precede the operands."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo, cli_version=NEW_CLI_VERSION),
    )

    code, stdout, stderr = run_identifier(
        isolated_env,
        "--write",
        "--accept-cli-version",
        NEW_CLI_VERSION,
        SENTINEL,
        SINCE,
        old_log,
    )

    assert code == 0, stderr
    assert f"accepted CLI version change: {CLI_VERSION} -> {NEW_CLI_VERSION}" in stdout
    assert (isolated_env.state / "active-codex-thread.json").exists()


def test_exactly_one_candidate_prints_summary(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """One matching generated rollout is selected and summarized."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = candidate_path(isolated_env)
    write_records(candidate, valid_records(thread_id="thread-candidate", cwd=isolated_env.repo))

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 0, stderr
    assert "candidates: 1; unreadable look-alikes: 0" in stdout
    assert f"thread-candidate  2040-01-02T03:04:05Z  {candidate}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize("count", [0, 2])
def test_requires_exactly_one_candidate(isolated_env: IsolatedEnvironment, tmp_path: Path, count: int) -> None:
    """Zero or multiple matching rollouts are ambiguous."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    for number in range(count):
        write_records(
            candidate_path(isolated_env, str(number)),
            valid_records(thread_id=f"thread-{number}", cwd=isolated_env.repo),
        )

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert f"candidates: {count}; unreadable look-alikes: 0" in stdout
    assert "exactly one readable candidate" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source", "generated-other-source"),
        ("originator", "generated-other-originator"),
        ("cwd", "generated-relative-cwd"),
        ("timestamp", "2039-01-01T00:00:00Z"),
        ("timestamp", "2038-12-31T23:59:59Z"),
    ],
    ids=["source", "originator", "cwd", "created-at-since", "created-before-since"],
)
def test_candidate_metadata_filters(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    """Nonmatching source, originator, cwd or creation time is ignored."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = valid_records(thread_id="thread-filtered", cwd=isolated_env.repo)
    cast("dict[str, object]", candidate[0]["payload"])[field] = value
    write_records(candidate_path(isolated_env), candidate)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 1
    assert "candidates: 0; unreadable look-alikes: 0" in stdout


def test_wrong_sentinel_is_filtered_but_trailing_newlines_are_ignored(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Composer identity is exact apart from trailing newlines."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = candidate_path(isolated_env)
    write_records(candidate, valid_records(thread_id="thread-candidate", cwd=isolated_env.repo, sentinel="wrong"))
    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)
    assert code == 1
    assert "candidates: 0" in stdout

    write_records(candidate, valid_records(thread_id="thread-candidate", cwd=isolated_env.repo, sentinel=SENTINEL))
    code, stdout, stderr = run_identifier(isolated_env, SENTINEL + "\n\n", SINCE, old_log)
    assert code == 0, stderr
    assert "candidates: 1" in stdout


def test_old_log_is_skipped_during_discovery(isolated_env: IsolatedEnvironment) -> None:
    """The reference rollout cannot identify itself as the new thread."""
    old_log = candidate_path(isolated_env, "old")
    write_records(old_log, valid_records(thread_id="thread-old", cwd=isolated_env.repo))

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 1
    assert "candidates: 0" in stdout


@pytest.mark.parametrize("kind", ["malformed", "wrong-first"])
@pytest.mark.parametrize("newer", [False, True])
def test_unreadable_look_alikes_fail_only_when_newer(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    kind: str,
    newer: bool,
) -> None:
    """Old damaged noise is ignored, while a new look-alike is ambiguous."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(candidate_path(isolated_env, "valid"), valid_records(thread_id="thread-valid", cwd=isolated_env.repo))
    damaged = candidate_path(isolated_env, "damaged")
    damaged.write_text("{not JSON}\n" if kind == "malformed" else '{"type": "turn_context"}\n', encoding="utf-8")
    stamp = 2_208_988_800 if newer else 946_684_800
    os.utime(damaged, (stamp, stamp))

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == (1 if newer else 0)
    assert f"unreadable look-alikes: {1 if newer else 0}" in stdout
    assert ("UNREADABLE" in stdout) is newer


def test_refuses_unreadable_old_log(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """A candidate cannot be compared against a damaged reference."""
    old_log = tmp_path / "old-rollout.jsonl"
    old_log.write_text("{not JSON}\n", encoding="utf-8")
    write_records(candidate_path(isolated_env), valid_records(thread_id="thread-valid", cwd=isolated_env.repo))

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 1
    assert "FAIL: old log:" in stdout
    assert "malformed JSON" in stdout


@pytest.mark.parametrize("side", ["candidate", "old"])
def test_refuses_missing_turn_context(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    side: str,
) -> None:
    """Both the candidate and reference must establish a profile."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = candidate_path(isolated_env)
    new_records = valid_records(thread_id="thread-valid", cwd=isolated_env.repo)
    if side == "candidate":
        new_records = [record for record in new_records if record["type"] != "turn_context"]
    else:
        old_records = valid_records(thread_id="thread-old", cwd=isolated_env.repo, sentinel="old sentinel")
        write_records(old_log, [record for record in old_records if record["type"] != "turn_context"])
    write_records(candidate, new_records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert "FAIL: missing turn_context" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize("stopping_key", STOPPING_KEYS)
def test_refuses_drift_on_each_stopping_key(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    stopping_key: str,
) -> None:
    """Every behavioural-profile difference stops identification."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records(thread_id="thread-valid", cwd=isolated_env.repo)
    cast("dict[str, object]", records[1]["payload"])[stopping_key] = "generated drift"
    write_records(candidate_path(isolated_env), records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert f"DIFF {stopping_key}:" in stdout
    assert f"profile differs from the old thread: {stopping_key}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize("diagnostic_key", ["timezone", "multi_agent_version", "disabled_plugin_ids"])
def test_diagnostic_drift_is_printed_but_allowed(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    diagnostic_key: str,
) -> None:
    """Diagnostic differences are visible without becoming stopping keys."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records(thread_id="thread-valid", cwd=isolated_env.repo)
    cast("dict[str, object]", records[1]["payload"])[diagnostic_key] = "generated diagnostic drift"
    write_records(candidate_path(isolated_env), records)

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 0, stderr
    assert f"diff (diagnostic) {diagnostic_key}:" in stdout


def test_relocates_only_equal_or_descendant_paths(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Cross-project comparison relocates path segments, not shared prefixes."""
    old_repo = tmp_path / "x" / "repo"
    prefix_peer = old_repo.with_name(old_repo.name + "-other")
    old_records = valid_records(thread_id="thread-old", cwd=old_repo, sentinel="old sentinel")
    old_context = cast("dict[str, object]", old_records[1]["payload"])
    old_context["workspace_roots"] = [str(old_repo), str(old_repo / "nested"), str(prefix_peer)]
    old_context["file_system_sandbox_policy"] = {"writable_roots": [str(old_repo / "write"), str(prefix_peer)]}
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, old_records)

    new_records = valid_records(thread_id="thread-new", cwd=isolated_env.repo)
    new_context = cast("dict[str, object]", new_records[1]["payload"])
    new_context["workspace_roots"] = [
        str(isolated_env.repo),
        str(isolated_env.repo / "nested"),
        str(prefix_peer),
    ]
    new_context["file_system_sandbox_policy"] = {"writable_roots": [str(isolated_env.repo / "write"), str(prefix_peer)]}
    write_records(candidate_path(isolated_env), new_records)

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 0, stderr
    assert f"profile compared relocated: {old_repo} -> {isolated_env.repo}" in stdout
    assert "same workspace_roots:" in stdout
    assert "same file_system_sandbox_policy:" in stdout


def test_write_records_only_stopping_profile_keys(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """--write records identity, provenance and only the behavioural baseline."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = candidate_path(isolated_env)
    write_records(candidate, valid_records(thread_id="thread-new", cwd=isolated_env.repo))

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 0, stderr
    active_path = isolated_env.state / "active-codex-thread.json"
    active = json.loads(active_path.read_text(encoding="utf-8"))
    assert active["thread_id"] == "thread-new"
    assert active["log_path"] == str(candidate)
    assert active["source"] == "vscode"
    assert active["originator"] == "codex_vscode"
    assert active["cwd"] == str(isolated_env.repo)
    assert active["created"] == "2040-01-02T03:04:05Z"
    assert active["sentinel"] == SENTINEL
    assert active["replaces_thread_log"] == str(old_log)
    assert set(active["profile_baseline"]) == set(STOPPING_KEYS)
    assert "recorded_at" in active
    assert f"written: {active_path}" in stdout


def test_identifies_new_profile_without_obsolete_personality(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An old personality key is ignored when the new profile omits it."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records(thread_id="thread-new", cwd=isolated_env.repo)
    new_context = cast("dict[str, object]", records[1]["payload"])
    new_context.pop("personality")
    write_records(candidate_path(isolated_env), records)

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 0, stderr
    active = json.loads((isolated_env.state / "active-codex-thread.json").read_text(encoding="utf-8"))
    assert set(active["profile_baseline"]) == set(STOPPING_KEYS)
    assert "personality" not in active["profile_baseline"]
    assert "ignored obsolete legacy key: personality (old present, new absent)" in stdout


def test_0164_effective_profile_matches_0162_and_records_sources(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An initial-turn settings event completes the reduced 0.164 context."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    candidate = candidate_path(isolated_env)
    write_records(candidate, valid_records_0164(thread_id="thread-new", cwd=isolated_env.repo))

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 0, stderr
    active = json.loads((isolated_env.state / "active-codex-thread.json").read_text(encoding="utf-8"))
    assert "personality" not in active["profile_baseline"]
    assert active["profile_baseline"]["workspace_roots"] == [str(isolated_env.repo)]
    assert "ignored obsolete legacy key: personality (old present, new present)" in stdout
    assert f'same workspace_roots: ["{isolated_env.repo}"] (source: thread_settings_applied)' in stdout
    assert 'same model: "synthetic-model" (source: turn_context)' in stdout


def test_identifier_refuses_0164_without_initial_turn_settings(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Missing fallback values make the candidate profile unknown."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records_0164(thread_id="thread-new", cwd=isolated_env.repo)
    records = [
        record
        for record in records
        if cast("dict[str, object]", record.get("payload") or {}).get("type") != "thread_settings_applied"
    ]
    write_records(candidate_path(isolated_env), records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert "unknown stopping keys: workspace_roots" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_ignores_settings_outside_initial_turn(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A later settings event cannot complete the initial profile."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records_0164(thread_id="thread-new", cwd=isolated_env.repo)
    settings = records.pop(-2)
    records.append(settings)
    write_records(candidate_path(isolated_env), records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert "unknown stopping keys: workspace_roots" in stdout


def test_identifier_ignores_obsolete_personality_value_difference(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Obsolete personality values never become a stopping difference."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records(thread_id="thread-new", cwd=isolated_env.repo)
    records.insert(-1, thread_settings_applied(cwd=isolated_env.repo, personality="different"))
    write_records(candidate_path(isolated_env), records)

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 0, stderr
    assert "ignored obsolete legacy key: personality (old present, new present)" in stdout


def test_identifier_ignores_personality_present_only_in_new_profile(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A new-only obsolete personality key is reported but does not stop."""
    old_records = valid_records(thread_id="thread-old", cwd=isolated_env.repo, sentinel="old sentinel")
    old_context = cast("dict[str, object]", old_records[1]["payload"])
    old_context.pop("personality")
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, old_records)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo),
    )

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 0, stderr
    assert "ignored obsolete legacy key: personality (old absent, new present)" in stdout


def test_identifier_refuses_exec_sourced_candidate(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An exec-sourced thread is not a visible-chat candidate."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    records = valid_records(thread_id="thread-exec", cwd=isolated_env.repo)
    metadata = cast("dict[str, object]", records[0]["payload"])
    metadata["source"] = "exec"
    write_records(candidate_path(isolated_env), records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 1
    assert "candidates: 0; unreadable look-alikes: 0" in stdout


@pytest.mark.parametrize("write", [False, True], ids=["dry-run", "write"])
def test_identifier_refuses_unaccepted_cli_version_change(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    write: bool,
) -> None:
    """A changed CLI version requires an explicit exact acceptance."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo, cli_version=NEW_CLI_VERSION),
    )
    options = ["--write"] if write else []

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, *options)

    assert code == 1
    assert f"old CLI version: {CLI_VERSION}" in stdout
    assert f"new CLI version: {NEW_CLI_VERSION}" in stdout
    assert f"--accept-cli-version {NEW_CLI_VERSION}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_refuses_wrong_accepted_cli_version(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """The accepted version must name the candidate's version exactly."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo, cli_version=NEW_CLI_VERSION),
    )

    code, stdout, _stderr = run_identifier(
        isolated_env,
        SENTINEL,
        SINCE,
        old_log,
        "--accept-cli-version",
        "0.165.0",
        "--write",
    )

    assert code == 1
    assert f"old CLI version: {CLI_VERSION}" in stdout
    assert f"new CLI version: {NEW_CLI_VERSION}" in stdout
    assert "--accept-cli-version 0.165.0" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_accepts_exact_new_cli_version(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An exact acceptance permits recording the changed candidate version."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo, cli_version=NEW_CLI_VERSION),
    )

    code, stdout, stderr = run_identifier(
        isolated_env,
        SENTINEL,
        SINCE,
        old_log,
        "--accept-cli-version",
        NEW_CLI_VERSION,
        "--write",
    )

    assert code == 0, stderr
    active = json.loads((isolated_env.state / "active-codex-thread.json").read_text(encoding="utf-8"))
    assert active.get("cli_version") == NEW_CLI_VERSION
    assert f"old CLI version: {CLI_VERSION}" in stdout
    assert f"new CLI version: {NEW_CLI_VERSION}" in stdout
    assert f"accepted CLI version change: {CLI_VERSION} -> {NEW_CLI_VERSION}" in stdout


def test_accept_cli_version_requires_value(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """The explicit acceptance option requires its VERSION argument."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(
        candidate_path(isolated_env),
        valid_records(thread_id="thread-new", cwd=isolated_env.repo, cli_version=NEW_CLI_VERSION),
    )

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--accept-cli-version")

    assert code == 2
    assert stdout == ""
    assert "--accept-cli-version requires VERSION" in stderr
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_keeps_equal_cli_version_behavior(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Equal old and candidate versions need no explicit acceptance."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(candidate_path(isolated_env), valid_records(thread_id="thread-new", cwd=isolated_env.repo))

    code, stdout, stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 0, stderr
    active = json.loads((isolated_env.state / "active-codex-thread.json").read_text(encoding="utf-8"))
    assert active.get("cli_version") == CLI_VERSION
    assert f"old CLI version: {CLI_VERSION}" in stdout
    assert f"new CLI version: {CLI_VERSION}" in stdout


def model_records(
    cwd: Path,
    model: str,
    *,
    thread_id: str = "thread-new",
    sentinel: str = SENTINEL,
    cli_version: str = CLI_VERSION,
) -> list[dict[str, object]]:
    """Build a completed synthetic turn with a structured collaboration mode."""
    records = valid_records(thread_id=thread_id, cwd=cwd, sentinel=sentinel, cli_version=cli_version)
    records[1] = turn_context(
        cwd=cwd,
        model=model,
        collaboration_mode={
            "mode": "default",
            "settings": {"model": model, "reasoning_effort": "high", "developer_instructions": None},
        },
    )
    return records


@pytest.mark.parametrize(
    ("options", "detail"),
    [
        pytest.param(("--accept-model",), "--accept-model requires MODEL", id="missing"),
        pytest.param(("--accept-model", "--write"), "--accept-model requires MODEL", id="option-as-value"),
        pytest.param(("--accept-model", ""), "--accept-model requires a non-empty MODEL", id="empty"),
        pytest.param(
            ("--accept-model", NEW_MODEL, "--accept-model", NEW_MODEL),
            "--accept-model specified more than once",
            id="duplicate",
        ),
    ],
)
def test_accept_model_usage_errors(isolated_env: IsolatedEnvironment, options: tuple[str, ...], detail: str) -> None:
    """The malformed option fails before loading the required project profile."""
    result = isolated_env.run(
        [PYTHON, "-I", IDENTIFIER, SENTINEL, SINCE, "old", "--write", *options],
        unset_env=("AGENT_CYCLE_PROFILE",),
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(f"codex-identify-thread: usage error: {detail};")
    assert result.stderr.count("\n") == 1
    assert "[--accept-model MODEL]" in result.stderr
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_suggests_exact_model_acceptance(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Without acceptance, a changed model still stops and the hint names the new one."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, model_records(isolated_env.repo, OLD_MODEL))
    write_records(candidate_path(isolated_env), model_records(isolated_env.repo, NEW_MODEL))

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert "profile differs from the old thread: model, collaboration_mode" in stdout
    assert f"rerun with --accept-model {NEW_MODEL}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize("new_model", [NEW_MODEL, OLD_MODEL], ids=["changed", "equal"])
def test_identifier_refuses_wrong_accepted_model(
    isolated_env: IsolatedEnvironment, tmp_path: Path, new_model: str
) -> None:
    """Even a case-only mismatch fails, whether or not the models changed."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, model_records(isolated_env.repo, OLD_MODEL))
    write_records(candidate_path(isolated_env), model_records(isolated_env.repo, new_model))

    code, stdout, _stderr = run_identifier(
        isolated_env, SENTINEL, SINCE, old_log, "--accept-model", new_model.upper(), "--write"
    )

    assert code == 1
    assert f"does not match new model {new_model!r}; old model is {OLD_MODEL!r}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize("side", ["old", "new"])
def test_identifier_refuses_inconsistent_collaboration_model(
    isolated_env: IsolatedEnvironment, tmp_path: Path, side: str
) -> None:
    """Each chat must agree with its own effective model before a switch can be accepted."""
    records = {
        "old": model_records(isolated_env.repo, OLD_MODEL),
        "new": model_records(isolated_env.repo, NEW_MODEL),
    }
    context = cast("dict[str, object]", records[side][1]["payload"])
    collaboration = cast("dict[str, dict[str, object]]", context["collaboration_mode"])
    collaboration["settings"]["model"] = "synthetic-inconsistent-model"
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, records["old"])
    write_records(candidate_path(isolated_env), records["new"])

    code, stdout, _stderr = run_identifier(
        isolated_env, SENTINEL, SINCE, old_log, "--accept-model", NEW_MODEL, "--write"
    )

    assert code == 1
    assert f"{side} thread's collaboration_mode.settings.model does not match its effective model" in stdout
    assert "accepted model change" not in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


@pytest.mark.parametrize(
    ("field", "value", "stopping_key"),
    [
        ("mode", "plan", "collaboration_mode"),
        ("reasoning_effort", "low", "collaboration_mode"),
        ("developer_instructions", "Generated instructions", "collaboration_mode"),
        ("extra_setting", True, "collaboration_mode"),
        ("extra_mode_field", True, "collaboration_mode"),
        ("effort", "low", "effort"),
        ("approval_policy", "never", "approval_policy"),
    ],
)
def test_identifier_model_acceptance_still_refuses_other_drift(
    isolated_env: IsolatedEnvironment, tmp_path: Path, field: str, value: object, stopping_key: str
) -> None:
    """Only the model and its nested duplicate are eligible for acceptance."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, model_records(isolated_env.repo, OLD_MODEL))
    records = model_records(isolated_env.repo, NEW_MODEL)
    context = cast("dict[str, object]", records[1]["payload"])
    collaboration = cast("dict[str, object]", context["collaboration_mode"])
    if stopping_key != "collaboration_mode":
        context[field] = value
    elif field in ("mode", "extra_mode_field"):
        collaboration[field] = value
    else:
        cast("dict[str, object]", collaboration["settings"])[field] = value
    write_records(candidate_path(isolated_env), records)

    code, stdout, _stderr = run_identifier(
        isolated_env, SENTINEL, SINCE, old_log, "--accept-model", NEW_MODEL, "--write"
    )

    assert code == 1
    assert f"profile differs from the old thread: {stopping_key}\n" in stdout
    assert "accepted model change" not in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_accepts_model_and_cli_version_without_writing(
    isolated_env: IsolatedEnvironment, tmp_path: Path
) -> None:
    """Both acceptances work together in a dry run with interspersed options."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, model_records(isolated_env.repo, OLD_MODEL))
    write_records(
        candidate_path(isolated_env), model_records(isolated_env.repo, NEW_MODEL, cli_version=NEW_CLI_VERSION)
    )

    code, stdout, stderr = run_identifier(
        isolated_env, "--accept-model", NEW_MODEL, SENTINEL, SINCE, "--accept-cli-version", NEW_CLI_VERSION, old_log
    )

    assert code == 0, stderr
    assert f"accepted model change: {OLD_MODEL} -> {NEW_MODEL}" in stdout
    assert f"accepted CLI version change: {CLI_VERSION} -> {NEW_CLI_VERSION}" in stdout
    assert not (isolated_env.state / "active-codex-thread.json").exists()


def test_identifier_appends_model_history_across_renewals(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Write the new baseline and keep each change, including through an equal-model renewal."""
    old_log = tmp_path / "old-rollout.jsonl"
    write_records(old_log, model_records(isolated_env.repo, OLD_MODEL))
    active_path = isolated_env.state / "active-codex-thread.json"
    history: list[dict[str, str]] = []
    current_model = OLD_MODEL
    since = SINCE
    for number, next_model in enumerate((NEW_MODEL, NEW_MODEL, OLD_MODEL)):
        candidate = candidate_path(isolated_env, str(number))
        next_records = model_records(isolated_env.repo, next_model, thread_id=f"thread-{number}")
        created = f"2040-01-02T03:04:0{number}Z"
        next_records[0] = session_meta(thread_id=f"thread-{number}", cwd=isolated_env.repo, timestamp=created)
        write_records(candidate, next_records)

        code, stdout, stderr = run_identifier(
            isolated_env, SENTINEL, "--accept-model", next_model, since, old_log, "--write"
        )

        assert code == 0, stderr
        active = json.loads(active_path.read_text(encoding="utf-8"))
        context = cast("dict[str, object]", next_records[1]["payload"])
        assert active["profile_baseline"] == {key: context[key] for key in STOPPING_KEYS}
        if current_model != next_model:
            assert f"accepted model change: {current_model} -> {next_model}" in stdout
            history.append({"old_model": current_model, "new_model": next_model, "accepted_at": active["recorded_at"]})
        else:
            assert "accepted model change" not in stdout
        assert active["model_history"] == history
        old_log, current_model, since = candidate, next_model, created


def test_identifier_refuses_to_erase_malformed_model_history(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """A same-model write must not overwrite an unreadable history."""
    old_log = make_old_log(tmp_path, isolated_env.repo)
    write_records(candidate_path(isolated_env), valid_records(thread_id="thread-new", cwd=isolated_env.repo))
    active_path = isolated_env.state / "active-codex-thread.json"
    original = json.dumps({"model_history": [{"old_model": "synthetic-incomplete-history"}]})
    active_path.write_text(original, encoding="utf-8")

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log, "--write")

    assert code == 1
    assert "active record has malformed model_history" in stdout
    assert active_path.read_text(encoding="utf-8") == original


def test_identifier_uses_old_turn_model_after_panel_change(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Changing the old chat's panel alone cannot authorize a renewal's model switch."""
    old_log = tmp_path / "old-rollout.jsonl"
    old_records = model_records(isolated_env.repo, OLD_MODEL)
    new_records = model_records(isolated_env.repo, NEW_MODEL)
    new_context = cast("dict[str, object]", new_records[1]["payload"])
    old_records.append(
        thread_settings_applied(
            cwd=isolated_env.repo, model=NEW_MODEL, collaboration_mode=new_context["collaboration_mode"]
        )
    )
    write_records(old_log, old_records)
    write_records(candidate_path(isolated_env), new_records)

    code, stdout, _stderr = run_identifier(isolated_env, SENTINEL, SINCE, old_log)

    assert code == 1
    assert "profile differs from the old thread: model, collaboration_mode" in stdout
    assert f"rerun with --accept-model {NEW_MODEL}" in stdout
