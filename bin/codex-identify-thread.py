#!/usr/bin/env python3.14
# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Fail-closed identification of a new visible Codex thread — agent-cycle project
"""Identify a new visible Codex thread, fail-closed, and record it as active.

Usage: codex-identify-thread.py [--accept-cli-version VERSION] [--accept-model MODEL]
       [--write] SENTINEL SINCE_ISO OLD_THREAD_LOG

Options may appear anywhere among the three positional operands.

SINCE_ISO must carry a time-zone offset (for example 2026-10-25T11:40:00+01:00).

A candidate is a rollout file under ~/.codex/sessions that parses
completely (codexlog.records), whose session_meta says source "vscode",
originator "codex_vscode", cwd the profile's repository, created after
SINCE_ISO, and whose INITIAL composer message (the first "user.text" item)
equals SENTINEL apart from trailing newlines (codexlog.canonical), in a
completed initial turn. Exactly one candidate must exist. Unparseable files
are reported and count as a failure when
they otherwise look like candidates (same source, originator and cwd).

It compares the candidate's first effective profile with the old thread's
latest effective profile on codexlog.STOPPING_KEYS, and prints DIAGNOSTIC_KEYS.
It also records the candidate's session_meta cli_version and reports both
threads' versions. A change fails unless --accept-cli-version names the
candidate's version exactly. A model change requires --accept-model naming
the candidate's model exactly. It accepts only the model and its duplicate
in collaboration_mode.settings.model, which must agree with the effective
model in each thread. Both options can be used together. When the old thread
belongs to another repository (the first chat of a project), its settings
are compared relocated:
every string that is the old repository's path, or a path under it, is moved to
the selected repository first. With --write and no unaccepted difference,
it writes active-codex-thread.json in the project's state directory and
appends any accepted model change to model_history.

The project is selected by the required AGENT_CYCLE_PROFILE file (codexlog).
"""

from __future__ import annotations

import json
import shlex
import sys
from datetime import datetime
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codexlog

USAGE = (
    "codex-identify-thread: usage error: {detail}; usage: codex-identify-thread.py "
    "[--accept-cli-version VERSION] [--accept-model MODEL] [--write] SENTINEL SINCE_ISO OLD_THREAD_LOG"
)
ACCEPT_OPTIONS = {"--accept-cli-version": "VERSION", "--accept-model": "MODEL"}


def parse_arguments(arguments: list[str]) -> tuple[str, datetime, Path, bool, dict[str, str]]:
    """Parse exactly three operands and the options, without reading state."""
    operands: list[str] = []
    write = False
    accept: dict[str, str] = {}
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--write":
            if write:
                raise ValueError("--write specified more than once")
            write = True
        elif argument in ACCEPT_OPTIONS:
            label = ACCEPT_OPTIONS[argument]
            if argument in accept:
                raise ValueError(f"{argument} specified more than once")
            if index + 1 >= len(arguments) or arguments[index + 1].startswith("--"):
                raise ValueError(f"{argument} requires {label}")
            value = arguments[index + 1]
            if not value:
                raise ValueError(f"{argument} requires a non-empty {label}")
            accept[argument] = value
            index += 1
        elif argument.startswith("--"):
            raise ValueError(f"unknown option {argument!r}")
        else:
            operands.append(argument)
        index += 1
    if len(operands) != 3:
        raise ValueError(f"expected 3 positional operands, got {len(operands)}")
    sentinel, since_iso, old_log = operands
    try:
        since = datetime.fromisoformat(since_iso)
    except ValueError:
        raise ValueError(f"SINCE_ISO is not a valid ISO date and time: {since_iso!r}") from None
    if since.tzinfo is None:
        raise ValueError("SINCE_ISO needs a time-zone offset")
    return sentinel, since, Path(old_log), write, accept


def relocate(value: object, old_root: str, new_root: str) -> object:
    """VALUE with each string that is OLD_ROOT, or a path under it, moved to NEW_ROOT."""
    if isinstance(value, str):
        if value == old_root or value.startswith(old_root + "/"):
            return new_root + value[len(old_root) :]
        return value
    if isinstance(value, list):
        return [relocate(item, old_root, new_root) for item in value]
    if isinstance(value, dict):
        return {key: relocate(item, old_root, new_root) for key, item in value.items()}
    return value


def collaboration_without_model(collaboration: object, model: object, side: str) -> dict[str, object]:
    """Verify the duplicate model, then remove only that field for comparison."""
    fields = collaboration if isinstance(collaboration, dict) else {}
    settings = fields.get("settings")
    if not isinstance(model, str) or not model or not isinstance(settings, dict) or settings.get("model") != model:
        raise codexlog.LogError(
            f"{side} thread's collaboration_mode.settings.model does not match its effective model {model!r}"
        )
    return {**fields, "settings": {key: value for key, value in settings.items() if key != "model"}}


def read_model_history(active: Path) -> list[dict[str, str]]:
    """Read the project's existing acceptance history before replacing its active record."""
    try:
        record = json.loads(active.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise codexlog.LogError(f"cannot read active record: {error}") from None
    if not isinstance(record, dict):
        raise codexlog.LogError("active record is not a JSON object")
    history = record.get("model_history", [])
    if not isinstance(history, list) or any(
        not isinstance(entry, dict)
        or set(entry) != {"old_model", "new_model", "accepted_at"}
        or not all(isinstance(value, str) and value for value in entry.values())
        for entry in history
    ):
        raise codexlog.LogError("active record has malformed model_history")
    return cast("list[dict[str, str]]", history)


def main() -> int:
    try:
        sentinel, since, old_log, write, accept = parse_arguments(sys.argv[1:])
    except ValueError as error:
        print(USAGE.format(detail=error), file=sys.stderr)
        return 2
    accept_cli_version = accept.get("--accept-cli-version")
    accept_model = accept.get("--accept-model")
    try:
        profile = codexlog.load_project_profile()
    except codexlog.ProfileError as error:
        print(f"codex-identify-thread: configuration error: {error}", file=sys.stderr)
        return 2
    repository = str(profile.repository)
    active = profile.state / "active-codex-thread.json"
    candidates = []
    damaged = []
    for path in sorted((Path.home() / ".codex/sessions").rglob("rollout-*.jsonl")):
        if path.resolve() == old_log.resolve():
            continue
        try:
            first = json.loads(path.open(encoding="utf-8").readline())
            meta = first.get("payload") or {}
        except (OSError, ValueError) as error:
            # Unreadable metadata: ambiguous if the file is newer than SINCE.
            try:
                newer = datetime.fromtimestamp(path.stat().st_mtime).astimezone() > since
            except OSError:
                newer = True
            if newer:
                damaged.append((path, f"unreadable session_meta ({error})"))
            continue
        if first.get("type") != "session_meta":
            try:
                newer = datetime.fromtimestamp(path.stat().st_mtime).astimezone() > since
            except OSError:
                newer = True
            if newer:
                damaged.append((path, "first record is not session_meta"))
            continue
        if (meta.get("source"), meta.get("originator"), meta.get("cwd")) != ("vscode", "codex_vscode", repository):
            continue
        created = datetime.fromisoformat(meta["timestamp"].replace("Z", "+00:00"))
        if created <= since:
            continue
        try:
            recs = codexlog.records(path)
            _turn, text = codexlog.initial_composer(recs)
        except codexlog.LogError as error:
            damaged.append((path, str(error)))
            continue
        if codexlog.canonical(text) == codexlog.canonical(sentinel):
            candidates.append((path, meta, recs))
    print(f"candidates: {len(candidates)}; unreadable look-alikes: {len(damaged)}")
    for path, meta, _recs in candidates:
        print(f"  {meta['id']}  {meta['timestamp']}  {path}")
    for path, problem in damaged:
        print(f"  UNREADABLE {path}: {problem}")
    if len(candidates) != 1 or damaged:
        print("FAIL: exactly one readable candidate, and no unreadable look-alike, is required")
        return 1
    path, meta, recs = candidates[0]
    try:
        old_recs = codexlog.records(old_log)
    except codexlog.LogError as error:
        print(f"FAIL: old log: {error}")
        return 1
    try:
        new_cli_version = codexlog.session_cli_version(meta)
        old_cli_version = codexlog.session_cli_version(codexlog.session_meta(old_recs))
    except codexlog.LogError as error:
        print(f"FAIL: {error}")
        return 1
    print(f"  old CLI version: {old_cli_version}")
    print(f"  new CLI version: {new_cli_version}")
    if accept_cli_version is not None and accept_cli_version != new_cli_version:
        print(
            f"FAIL: --accept-cli-version {accept_cli_version} does not match new CLI version "
            f"{new_cli_version}; old CLI version is {old_cli_version}"
        )
        return 1
    if old_cli_version != new_cli_version:
        if accept_cli_version is None:
            print(
                f"FAIL: CLI version changed from {old_cli_version} to {new_cli_version}; "
                f"rerun with --accept-cli-version {new_cli_version}"
            )
            return 1
        print(f"  accepted CLI version change: {old_cli_version} -> {new_cli_version}")
    try:
        new, new_sources = codexlog.initial_effective_profile(recs)
        old, _old_sources = codexlog.latest_effective_profile(old_recs)
        new_legacy = codexlog.initial_legacy_profile_keys(recs)
        old_legacy = codexlog.latest_legacy_profile_keys(old_recs)
    except codexlog.LogError as error:
        print(f"FAIL: {error}")
        return 1
    old_model, new_model = old["model"], new["model"]
    model_changed = old_model != new_model
    if accept_model is not None and accept_model != new_model:
        print(
            f"FAIL: --accept-model {accept_model!r} does not match new model {new_model!r}; old model is {old_model!r}"
        )
        return 1
    accept_change = model_changed and accept_model is not None
    old_collaboration, new_collaboration = old["collaboration_mode"], new["collaboration_mode"]
    if accept_change:
        try:
            old_collaboration = collaboration_without_model(old_collaboration, old_model, "old")
            new_collaboration = collaboration_without_model(new_collaboration, new_model, "new")
        except codexlog.LogError as error:
            print(f"FAIL: {error}")
            return 1
    # A first chat for another project takes its settings from a chat of
    # another repository: compare them relocated to the selected one.
    old_cwd = codexlog.session_meta(old_recs).get("cwd")
    if isinstance(old_cwd, str) and old_cwd != repository:
        print(f"  profile compared relocated: {old_cwd} -> {repository}")
        old = {k: relocate(v, old_cwd, repository) for k, v in old.items()}
        old_collaboration = relocate(old_collaboration, old_cwd, repository)
    old["model"] = old_model
    differences = [k for k in codexlog.STOPPING_KEYS if new[k] != old[k]]
    for key in codexlog.STOPPING_KEYS:
        print(
            f"  {'DIFF' if key in differences else 'same'} {key}: {json.dumps(new[key])[:160]} "
            f"(source: {new_sources[key]})"
        )
    for key in codexlog.LEGACY_PROFILE_KEYS:
        if key in old_legacy or key in new_legacy:
            old_presence = "present" if key in old_legacy else "absent"
            new_presence = "present" if key in new_legacy else "absent"
            print(f"  ignored obsolete legacy key: {key} (old {old_presence}, new {new_presence})")
    new_context, old_context = codexlog.turn_contexts(recs)[0], codexlog.turn_contexts(old_recs)[-1]
    for key in codexlog.DIAGNOSTIC_KEYS:
        print(
            f"  {'same' if new_context.get(key) == old_context.get(key) else 'diff (diagnostic)'} {key}: "
            f"{json.dumps(new_context.get(key))[:160]}"
        )
    stopping = differences
    if accept_change:
        covered = {"model"}
        if old_collaboration == new_collaboration:
            covered.add("collaboration_mode")
        stopping = [key for key in differences if key not in covered]
    if stopping:
        print("FAIL: behavioural profile differs from the old thread: " + ", ".join(stopping))
        if model_changed and accept_model is None:
            print(f"  rerun with --accept-model {shlex.quote(str(new_model))} to accept the model change")
        return 1
    if write:
        try:
            history = read_model_history(active)
            recorded_at = datetime.now().astimezone().isoformat(timespec="seconds")
            if accept_change:
                history.append({"old_model": old_model, "new_model": new_model, "accepted_at": recorded_at})
            codexlog.atomic_write(
                active,
                json.dumps(
                    {
                        "thread_id": meta["id"],
                        "log_path": str(path),
                        "source": meta.get("source"),
                        "originator": meta.get("originator"),
                        "cwd": meta.get("cwd"),
                        "created": meta["timestamp"],
                        "cli_version": new_cli_version,
                        "cli_version_history": [],
                        "model_history": history,
                        "sentinel": sentinel,
                        "recorded_at": recorded_at,
                        "replaces_thread_log": str(old_log),
                        "profile_baseline": new,
                    },
                    indent=2,
                )
                + "\n",
            )
        except (codexlog.LogError, OSError) as error:
            print(f"FAIL: {error}")
            return 1
    if accept_change:
        print(f"  accepted model change: {old_model} -> {new_model}")
    if write:
        print(f"written: {active}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
