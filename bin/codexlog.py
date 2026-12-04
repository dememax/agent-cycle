# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Strict reader of Codex rollout logs, shared by the tools — agent-cycle project

"""Strict reading of a Codex rollout log, shared by the S0 tools.

Every function fails closed: a malformed line, a missing record or an
ambiguous structure raises ``LogError`` instead of being skipped.
"""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Iterator


def atomic_write(path: Path, content: str | bytes) -> None:
    """Publish exact bytes or UTF-8 text by an fsynced same-directory rename."""
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content.encode("utf-8") if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


class ProfileError(ValueError):
    """A project profile cannot be selected or read without guessing."""


@dataclass(frozen=True)
class ValidationStep:
    """One shell-free validation command from a version-2 profile."""

    name: str
    arguments: tuple[str, ...]
    environment: tuple[tuple[str, str], ...]
    pytest: bool
    always_show: bool
    require_clean: bool


@dataclass(frozen=True)
class ProjectProfile:
    """Project paths and optional version-2 validation commands."""

    name: str
    repository: Path
    state: Path
    validation: tuple[ValidationStep, ...] = ()


PROFILE_KEYS = frozenset(("profile_version", "name", "repository", "state"))
VALIDATION_KEYS = frozenset(("name", "arguments", "environment", "pytest", "always_show", "require_clean"))
RETIRED_PROFILE_VARIABLES = ("AGENT_CYCLE_REPO", "AGENT_CYCLE_STATE", "S0_STATE_DIR")


def _require_canonical_path_spelling(profile_path: Path, key: str, value: str, relative_part: str) -> None:
    """Reject lexical path components that Path would silently normalize."""
    if value.endswith("/") or any(component in ("", ".", "..") for component in relative_part.split("/")):
        raise ProfileError(
            f'{profile_path}: {key}: expected a canonical path (no empty, "." or ".." component, no trailing "/")'
        )


def _profile_value_path(profile_path: Path, key: str, value: object) -> Path:
    """Validate and expand one path from a selected profile."""
    if not isinstance(value, str):
        raise ProfileError(f"{profile_path}: {key}: expected a string path")
    if value.startswith("~/"):
        _require_canonical_path_spelling(profile_path, key, value, value[2:])
        home = os.environ.get("HOME")
        if not home or not Path(home).is_absolute():
            raise ProfileError(f"{profile_path}: {key}: cannot expand ~/ because HOME is not absolute")
        return Path(home) / value[2:]
    path = Path(value)
    if not path.is_absolute():
        raise ProfileError(f"{profile_path}: {key}: expected absolute or starting with ~/")
    _require_canonical_path_spelling(profile_path, key, value, value[1:])
    return path


def _validation_flag(profile_path: Path, index: int, step: dict[str, Any], key: str) -> bool:
    """Read one optional boolean validation flag without accepting integers."""
    value = step.get(key, False)
    if type(value) is not bool:
        raise ProfileError(f"{profile_path}: validation[{index}].{key}: expected a boolean")
    return value


def _validation_steps(profile_path: Path, value: object) -> tuple[ValidationStep, ...]:
    """Validate the exact version-2 validation-step grammar."""
    if not isinstance(value, list) or not value:
        raise ProfileError(f"{profile_path}: validation: expected a non-empty array of tables")
    parsed = []
    names: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ProfileError(f"{profile_path}: validation[{index}]: expected a table")
        unknown = item.keys() - VALIDATION_KEYS
        if unknown:
            key = sorted(unknown)[0]
            raise ProfileError(f"{profile_path}: validation[{index}].{key}: unknown key")
        for key in ("name", "arguments"):
            if key not in item:
                raise ProfileError(f"{profile_path}: validation[{index}].{key}: missing required key")
        name = item["name"]
        if not isinstance(name, str) or not name:
            raise ProfileError(f"{profile_path}: validation[{index}].name: expected a non-empty string")
        if name in names:
            raise ProfileError(f"{profile_path}: validation[{index}].name: duplicate name {name!r}")
        names.add(name)
        arguments = item["arguments"]
        if (
            not isinstance(arguments, list)
            or not arguments
            or any(not isinstance(argument, str) or not argument for argument in arguments)
        ):
            raise ProfileError(
                f"{profile_path}: validation[{index}].arguments: expected a non-empty array of non-empty strings"
            )
        environment = item.get("environment", {})
        if not isinstance(environment, dict) or any(
            not isinstance(key, str)
            or not key
            or "=" in key
            or "\0" in key
            or not isinstance(environment_value, str)
            or "\0" in environment_value
            for key, environment_value in environment.items()
        ):
            raise ProfileError(
                f"{profile_path}: validation[{index}].environment: expected valid string environment entries"
            )
        parsed.append(
            ValidationStep(
                name=name,
                arguments=tuple(arguments),
                environment=tuple(environment.items()),
                pytest=_validation_flag(profile_path, index, item, "pytest"),
                always_show=_validation_flag(profile_path, index, item, "always_show"),
                require_clean=_validation_flag(profile_path, index, item, "require_clean"),
            )
        )
    return tuple(parsed)


def load_project_profile() -> ProjectProfile:
    """Load the required exact version-1 or version-2 selected profile."""
    for variable in RETIRED_PROFILE_VARIABLES:
        if variable in os.environ:
            raise ProfileError(f"{variable}: retired; unset it and use AGENT_CYCLE_PROFILE")
    if "AGENT_CYCLE_PROFILE" not in os.environ:
        raise ProfileError("AGENT_CYCLE_PROFILE: is unset")
    selected = os.environ["AGENT_CYCLE_PROFILE"]
    profile_path = Path(selected)
    if not profile_path.is_absolute():
        raise ProfileError(f"AGENT_CYCLE_PROFILE: must be an absolute path, not {selected!r}")
    try:
        with profile_path.open("rb") as stream:
            profile = tomllib.load(stream)
    except OSError as error:
        raise ProfileError(f"{profile_path}: profile: cannot read ({error})") from None
    except tomllib.TOMLDecodeError as error:
        raise ProfileError(f"{profile_path}: profile: invalid TOML ({error})") from None
    if "profile_version" not in profile:
        raise ProfileError(f"{profile_path}: profile_version: missing required key")
    version = profile["profile_version"]
    if type(version) is not int or version not in (1, 2):
        raise ProfileError(f"{profile_path}: profile_version: expected integer 1 or 2")
    keys = PROFILE_KEYS if version == 1 else PROFILE_KEYS | {"validation"}
    missing = keys - profile.keys()
    if missing:
        key = sorted(missing)[0]
        raise ProfileError(f"{profile_path}: {key}: missing required key")
    unknown = profile.keys() - keys
    if unknown:
        key = sorted(unknown)[0]
        raise ProfileError(f"{profile_path}: {key}: unknown key")
    name = profile["name"]
    if not isinstance(name, str) or not name:
        raise ProfileError(f"{profile_path}: name: expected a non-empty string")
    return ProjectProfile(
        name=name,
        repository=_profile_value_path(profile_path, "repository", profile["repository"]),
        state=_profile_value_path(profile_path, "state", profile["state"]),
        validation=_validation_steps(profile_path, profile["validation"]) if version == 2 else (),
    )


STOPPING_KEYS = (
    "cwd",
    "workspace_roots",
    "approval_policy",
    "approvals_reviewer",
    "sandbox_policy",
    "permission_profile",
    "active_permission_profile",
    "file_system_sandbox_policy",
    "model",
    "effort",
    "collaboration_mode",
)
LEGACY_PROFILE_KEYS = ("personality",)
DIAGNOSTIC_KEYS = ("timezone", "multi_agent_version", "disabled_plugin_ids")
THREAD_SETTINGS_KEYS = {"workspace_roots": "runtime_workspace_roots", "effort": "reasoning_effort"}


class LogError(Exception):
    pass


class IncompleteLastLine(LogError):
    """The last line has no newline yet: the log may still be being written."""


def canonical(text: str) -> str:
    """The comparison form of a composer text: trailing newlines removed, nothing else.

    A shell's command substitution drops a prompt's final newline; every
    other character, including leading or trailing spaces, must match.
    """
    return text.rstrip("\n")


def iter_records(path: Path) -> Iterator[dict[str, Any]]:
    """Yield strict LF-delimited JSON objects lazily; nothing is skipped."""
    count = 0
    with Path(path).open(encoding="utf-8", newline="\n") as stream:
        for number, line in enumerate(stream, 1):
            count = number
            if not line.endswith("\n"):
                raise IncompleteLastLine(f"{path}:{number}: incomplete last line")
            try:
                record = json.loads(line)
            except ValueError as error:
                raise LogError(f"{path}:{number}: malformed JSON ({error})") from None
            if not isinstance(record, dict):
                raise LogError(f"{path}:{number}: not an object")
            yield record
    if count == 0:
        raise LogError(f"{path}: empty log")


def records(path: Path) -> list[dict[str, Any]]:
    """Read every strict LF-delimited JSON object; nothing is skipped."""
    return list(iter_records(path))


def session_meta(recs: list[dict[str, Any]]) -> dict[str, Any]:
    first = recs[0]
    if first.get("type") != "session_meta":
        raise LogError("first record is not session_meta")
    return first.get("payload") or {}


def session_cli_version(meta: dict[str, Any]) -> str:
    """Return the non-empty CLI version anchored by session metadata."""
    value = meta.get("cli_version")
    if not isinstance(value, str) or not value:
        raise LogError("session_meta lacks a non-empty cli_version")
    return value


def composer_messages(recs: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    """(index, turn_id, text) of each composer message, in log order.

    A composer message is a user-role response item whose metadata
    ``content_item_kinds`` is exactly ["user.text"]; injected items
    (AGENTS.md, environment, app state) carry other kinds.
    """
    out: list[tuple[int, str, str]] = []
    for index, record in enumerate(recs):
        payload = record.get("payload") or {}
        if record.get("type") != "response_item" or payload.get("type") != "message" or payload.get("role") != "user":
            continue
        meta = payload.get("internal_chat_message_metadata_passthrough") or {}
        if meta.get("content_item_kinds") != ["user.text"]:
            continue
        text = "".join(
            part.get("text", "") for part in payload.get("content") or [] if part.get("type") == "input_text"
        )
        out.append((index, cast("str", meta.get("turn_id")), text))
    return out


def turn_states(recs: list[dict[str, Any]]) -> dict[str, dict[str, int | None]]:
    """Per turn ID: index of task_started and of its later task_complete."""
    states: dict[str, dict[str, int | None]] = {}
    for index, record in enumerate(recs):
        payload = record.get("payload") or {}
        kind = payload.get("type")
        if record.get("type") != "event_msg" or kind not in ("task_started", "task_complete"):
            continue
        turn = payload.get("turn_id")
        if not turn:
            raise LogError(f"record {index}: {kind} without turn_id")
        state = states.setdefault(turn, {"started": None, "complete": None})
        if kind == "task_started":
            if state["started"] is not None:
                raise LogError(f"turn {turn}: started twice")
            state["started"] = index
        else:
            if state["started"] is None or index < state["started"]:
                raise LogError(f"turn {turn}: complete before start")
            if state["complete"] is not None:
                raise LogError(f"turn {turn}: completed twice")
            state["complete"] = index
    return states


def running_turns(recs: list[dict[str, Any]]) -> list[str]:
    return [turn for turn, state in turn_states(recs).items() if state["complete"] is None]


def initial_composer(recs: list[dict[str, Any]]) -> tuple[str, str]:
    """(turn_id, text) of the thread's first composer message; its turn must be complete."""
    messages = composer_messages(recs)
    if not messages:
        raise LogError("no composer message")
    _index, turn, text = messages[0]
    states = turn_states(recs)
    if turn not in states or states[turn]["complete"] is None:
        raise LogError("the initial composer turn is not complete")
    return turn, text


def turn_contexts(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r.get("payload") or {} for r in recs if r.get("type") == "turn_context"]


def _thread_settings(record: dict[str, Any], index: int) -> dict[str, Any] | None:
    """Return one applied settings mapping, or None for another record."""
    payload = record.get("payload") or {}
    if record.get("type") != "event_msg" or payload.get("type") != "thread_settings_applied":
        return None
    settings = payload.get("thread_settings")
    if not isinstance(settings, dict):
        raise LogError(f"record {index}: thread_settings_applied without thread_settings object")
    return settings


def _effective_profile(
    context: dict[str, Any],
    settings: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Complete one turn context from applied settings without overriding it."""
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    unknown: list[str] = []
    for key in STOPPING_KEYS:
        settings_key = THREAD_SETTINGS_KEYS.get(key, key)
        if key in context and context[key] is not None:
            values[key] = context[key]
            sources[key] = "turn_context"
        elif settings is not None and settings_key in settings and settings[settings_key] is not None:
            values[key] = settings[settings_key]
            sources[key] = "thread_settings_applied"
        else:
            unknown.append(key)
    if unknown:
        raise LogError("unknown stopping keys: " + ", ".join(unknown))
    return values, sources


def _profile_inputs(
    recs: list[dict[str, Any]],
    *,
    initial: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Select one context and the settings events allowed to complete it."""
    contexts = turn_contexts(recs)
    if not contexts:
        raise LogError("missing turn_context")
    if initial:
        turn, _text = initial_composer(recs)
        state = turn_states(recs)[turn]
        start, complete = state["started"], state["complete"]
        if start is None or complete is None:
            raise LogError("the initial composer turn is not complete")
        context = contexts[0]
        indexes = range(start + 1, complete)
    else:
        context = contexts[-1]
        indexes = range(len(recs))
    settings = None
    for index in indexes:
        candidate = _thread_settings(recs[index], index)
        if candidate is not None:
            settings = candidate
    return context, settings


def latest_effective_profile(recs: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, str]]:
    """The latest turn context, completed from the latest settings event anywhere."""
    context, settings = _profile_inputs(recs, initial=False)
    return _effective_profile(context, settings)


def stopping_settings_after_latest_context(recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the latest non-null value supplied for each stopping key after the last context."""
    values: dict[str, Any] = {}
    for index in reversed(range(len(recs))):
        record = recs[index]
        if record.get("type") == "turn_context":
            break
        settings = _thread_settings(record, index)
        if settings is not None:
            for key in STOPPING_KEYS:
                value = settings.get(THREAD_SETTINGS_KEYS.get(key, key))
                if value is not None:
                    values.setdefault(key, value)
    return values


def initial_effective_profile(recs: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, str]]:
    """The first context, completed only by settings inside its initial turn."""
    context, settings = _profile_inputs(recs, initial=True)
    return _effective_profile(context, settings)


def _legacy_profile_keys(context: dict[str, Any], settings: dict[str, Any] | None) -> set[str]:
    """Return obsolete profile keys supplied by a context or its fallback settings."""
    present = set()
    for key in LEGACY_PROFILE_KEYS:
        settings_key = THREAD_SETTINGS_KEYS.get(key, key)
        if context.get(key) is not None or (settings is not None and settings.get(settings_key) is not None):
            present.add(key)
    return present


def latest_legacy_profile_keys(recs: list[dict[str, Any]]) -> set[str]:
    """Obsolete keys supplied to the latest context by the latest settings event."""
    context, settings = _profile_inputs(recs, initial=False)
    return _legacy_profile_keys(context, settings)


def initial_legacy_profile_keys(recs: list[dict[str, Any]]) -> set[str]:
    """Obsolete keys supplied to the first context inside its initial turn."""
    context, settings = _profile_inputs(recs, initial=True)
    return _legacy_profile_keys(context, settings)


def profile_baseline(value: object) -> dict[str, Any]:
    """Validate and normalize a current or legacy active-record profile."""
    if not isinstance(value, dict):
        raise LogError("malformed profile_baseline: expected an object")
    invalid = [key for key in STOPPING_KEYS if key not in value or value[key] is None]
    if invalid:
        raise LogError("malformed profile_baseline: missing or null stopping keys: " + ", ".join(invalid))
    null_legacy = [key for key in LEGACY_PROFILE_KEYS if key in value and value[key] is None]
    if null_legacy:
        raise LogError("malformed profile_baseline: null legacy profile keys: " + ", ".join(null_legacy))
    extra = sorted(value.keys() - set(STOPPING_KEYS) - set(LEGACY_PROFILE_KEYS))
    if extra:
        raise LogError("malformed profile_baseline: unexpected keys: " + ", ".join(extra))
    return {key: value[key] for key in STOPPING_KEYS}
