# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Black-box characterization of post-turn auditing — agent-cycle project

from __future__ import annotations

import hashlib
import json
import os
from typing import TYPE_CHECKING

import pytest

from .conftest import PYTHON, ROOT, IsolatedEnvironment
from .rollout import record, task_complete, task_started, write_records

if TYPE_CHECKING:
    from pathlib import Path

AUDIT = ROOT / "bin" / "audit-turn.py"
IMPLEMENTATION_SCHEMA = ROOT / "schemas" / "implementation-result-v1.json"
REVIEW_SCHEMA = ROOT / "schemas" / "review-result-v1.json"
VALID_RESULT = '{"status":"ok"}'


def tool_call(command: str, workdir: str) -> dict[str, object]:
    """Build the nested exec_command shape inspected by the auditor."""
    arguments = (
        'await tools.exec_command({cmd:"'
        + command
        + '",workdir:"'
        + workdir
        + '",sandbox_permissions:"require_escalated"})'
    )
    return record("response_item", {"type": "custom_tool_call", "arguments": arguments})


def tool_input(source: str) -> dict[str, object]:
    """Build one generated custom-tool source input."""
    return record("response_item", {"type": "custom_tool_call", "input": source})


def function_call(arguments: object) -> dict[str, object]:
    """Build a generated function_call with structural JSON arguments."""
    raw = json.dumps(arguments) if not isinstance(arguments, str) else arguments
    return record("response_item", {"type": "function_call", "arguments": raw})


def escalated_function_call(command: str, workdir: str) -> dict[str, object]:
    """Build one structurally encoded escalated command."""
    return function_call(
        {
            "cmd": command,
            "workdir": workdir,
            "sandbox_permissions": "require_escalated",
        }
    )


def assistant_message(text: str | list[dict[str, str]], *, phase: str | None = None) -> dict[str, object]:
    """Build a generated assistant message with optional phase metadata."""
    payload: dict[str, object] = {"type": "message", "role": "assistant", "content": text}
    if phase is not None:
        payload["phase"] = phase
    return record("response_item", payload)


def write_schema(path: Path) -> None:
    """Write the minimal generated result contract used by audit tests."""
    path.write_text(
        json.dumps(
            {
                "required": ["status"],
                "properties": {"status": {"enum": ["ok"]}},
            }
        )
        + "\n",
        encoding="utf-8",
    )


def run_audit(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    records: list[dict[str, object]],
    *,
    start: int = 0,
    extra_env: dict[str, str] | None = None,
    name: str = "audit",
    schema_path: Path | None = None,
    log_text: str | None = None,
) -> tuple[int, str, str, Path]:
    """Run the auditor on a generated log and schema."""
    log = tmp_path / f"{name}.jsonl"
    output = tmp_path / f"{name}-output"
    output.mkdir()
    if log_text is None:
        write_records(log, records)
    else:
        log.write_text(log_text, encoding="utf-8")
    if schema_path is None:
        schema_path = tmp_path / f"{name}-schema.json"
        write_schema(schema_path)
    result = isolated_env.run(
        [PYTHON, "-I", AUDIT, log, str(start), schema_path, output],
        extra_env=extra_env,
    )
    return result.returncode, result.stdout, result.stderr, output


def completed_log(*records: dict[str, object], final: str = VALID_RESULT) -> list[dict[str, object]]:
    """Append a valid final response and completion event."""
    return [*records, assistant_message(final), task_complete("turn-audit")]


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param((), id="missing-operands"),
        pytest.param(
            ("generated-log", "not-an-integer", "generated-schema", "generated-output"),
            id="start-line",
        ),
    ],
)
def test_command_line_errors_are_one_line_usage_failures(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    arguments: tuple[str, ...],
) -> None:
    """Missing operands and a non-integer START_LINE never raise a traceback."""
    resolved = tuple(
        str(tmp_path / argument) if argument.startswith("generated-") else argument for argument in arguments
    )

    result = isolated_env.run([PYTHON, "-I", AUDIT, *resolved])

    assert result.returncode == 16
    assert result.stdout == ""
    assert result.stderr.startswith("audit-turn: usage error:")
    assert result.stderr.count("\n") == 1
    assert not (tmp_path / "generated-output").exists()


RESULT_START = "2040-01-01T00:00:00.123Z"
RESULT_END = "2040-01-01T00:00:02.456Z"
RESULT_START_NS = 2_208_988_800_123_000_000
RESULT_END_NS = 2_208_988_802_456_000_000
RESULT_BYTES = b' {\r\n  "status" : "ok"\r\n}\r\n'


def result_file_turn() -> list[dict[str, object]]:
    """Make one selected turn with millisecond timestamps from the log clock."""
    return [
        task_started("turn-audit") | {"timestamp": RESULT_START},
        task_complete("turn-audit") | {"timestamp": RESULT_END},
    ]


def write_result_file(path: Path, data: bytes = RESULT_BYTES, *, modified: int = RESULT_START_NS) -> None:
    """Write generated result bytes and set their exact fixture time."""
    path.write_bytes(data)
    os.utime(path, ns=(modified, modified))


def prepare_result_audit(
    tmp_path: Path, records: list[dict[str, object]], *, stale_artifact: bool = False
) -> tuple[Path, Path, Path]:
    """Create the generated input log, schema and output directory."""
    log, schema, output = tmp_path / "rollout.jsonl", tmp_path / "schema.json", tmp_path / "output"
    write_records(log, records)
    write_schema(schema)
    output.mkdir()
    if stale_artifact:
        (output / "result.json").write_bytes(b'{"generated":"earlier audit"}\n')
    return log, schema, output


@pytest.mark.parametrize(
    ("options", "detail"),
    [
        (("--result-file",), "--result-file requires PATH"),
        (("--result-file", "--result-file"), "--result-file requires PATH"),
        (("--result-file", ""), "--result-file requires a non-empty PATH"),
        (("--result-file", "relative.json"), "--result-file requires an absolute PATH"),
        (("--result-file", "PATH", "--result-file", "PATH"), "--result-file specified more than once"),
    ],
    ids=["missing", "option-as-value", "empty", "relative", "duplicate"],
)
def test_result_file_usage(
    isolated_env: IsolatedEnvironment, tmp_path: Path, options: tuple[str, ...], detail: str
) -> None:
    """Syntax errors take precedence over profile and input reads."""
    log, schema, output = prepare_result_audit(tmp_path, result_file_turn(), stale_artifact=True)
    args = [str(tmp_path / "source.json") if value == "PATH" else value for value in options]

    result = isolated_env.run(
        [PYTHON, "-I", AUDIT, log, "0", schema, output, *args], unset_env=("AGENT_CYCLE_PROFILE",)
    )

    assert result.returncode == 16
    assert result.stdout == ""
    assert result.stderr == (
        f"audit-turn: usage error: {detail}; usage: audit-turn.py "
        "[--result-file PATH] THREAD_LOG START_LINE SCHEMA OUT_DIR\n"
    )
    assert {path.name for path in output.iterdir()} == {"result.json"}
    assert (output / "result.json").read_bytes() == b'{"generated":"earlier audit"}\n'


@pytest.mark.parametrize("cut", [True, False], ids=["cut", "receipt"])
def test_result_file_audits_bytes_independent_of_final_message(
    isolated_env: IsolatedEnvironment, tmp_path: Path, cut: bool
) -> None:
    """The schema verdict is independent of the final text and the turn error."""
    start, complete = result_file_turn()
    receipt = "Result written to the named path. ✓"
    if cut:
        complete = record(
            "event_msg",
            {
                "type": "task_complete",
                "turn_id": "turn-audit",
                "error": {"codex_error_info": "simulated_failure", "message": "cut final message"},
            },
        ) | {"timestamp": RESULT_END}
    previous = task_complete("turn-before")
    records = [previous, start, *([] if cut else [assistant_message(receipt)]), complete, assistant_message("later")]
    log, schema, output = prepare_result_audit(tmp_path, records, stale_artifact=True)
    source = tmp_path / 'result "generated".json'
    write_result_file(source, modified=RESULT_END_NS + 1_000_000)

    result = isolated_env.run([PYTHON, "-I", AUDIT, log, "--result-file", source, "1", schema, output])

    assert result.returncode == (4 if cut else 0), result.stderr
    diagnostic = json.dumps(str(source))
    expected_artifact = (
        f"result file: {diagnostic}; {len(RESULT_BYTES)} bytes; sha256 {hashlib.sha256(RESULT_BYTES).hexdigest()}"
    )
    expected_final = (
        "final message: absent (0 bytes)" if cut else f"final message: present ({len(receipt.encode())} bytes)"
    )
    assert result.stdout.splitlines() == [
        "connector calls: 0",
        "approvals_reviewer: None",
        *(["TURN ERROR: simulated_failure: cut final message"] if cut else []),
        expected_final,
        expected_artifact,
        "result: valid",
    ]
    assert (output / "result.json").read_bytes() == RESULT_BYTES
    assert (output / "final-reply.md").read_text(encoding="utf-8") == ("" if cut else receipt)


@pytest.mark.parametrize(
    ("messages", "answer", "cut"),
    [
        pytest.param([("Progress note", "commentary")], None, True, id="commentary-only-cut"),
        pytest.param(
            [("Progress note", "commentary"), ("Done ✓", "final_answer")], "Done ✓", False, id="final-after-commentary"
        ),
        pytest.param([("Draft", None), ("Legacy answer", None)], "Legacy answer", False, id="legacy-no-phases"),
        pytest.param(
            [("Earlier answer", "final_answer"), ("Last answer", "final_answer"), ("Late note", "commentary")],
            "Last answer",
            False,
            id="commentary-after-final",
        ),
        pytest.param(
            [("Tagged answer", "final_answer"), ("Unknown", "generated_phase"), ("Untagged", None)],
            "Tagged answer",
            False,
            id="mixed-with-final",
        ),
        pytest.param([("Untagged", None), ("Unknown", "generated_phase")], None, False, id="mixed-without-final"),
    ],
)
def test_result_file_selects_final_answer(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    messages: list[tuple[str, str | None]],
    answer: str | None,
    cut: bool,
) -> None:
    """File mode reports the same selected answer in its diagnostic and reply file."""
    started, completed = result_file_turn()
    if cut:
        completed = record(
            "event_msg",
            {"type": "task_complete", "turn_id": "turn-audit", "error": {"message": "cut final message"}},
        ) | {"timestamp": RESULT_END}
    log, schema, output = prepare_result_audit(
        tmp_path, [started, *(assistant_message(text, phase=phase) for text, phase in messages), completed]
    )
    source = tmp_path / "source.json"
    write_result_file(source)

    result = isolated_env.run([PYTHON, "-I", AUDIT, "--result-file", source, log, "0", schema, output])

    assert result.returncode == (4 if cut else 0), result.stderr
    assert "result: valid\n" in result.stdout
    assert (output / "result.json").read_bytes() == RESULT_BYTES
    expected_reply = (answer if answer is not None else "").encode("utf-8")
    expected_line = f"final message: {'present' if answer is not None else 'absent'} ({len(expected_reply)} bytes)"
    assert [line for line in result.stdout.splitlines() if line.startswith("final message:")] == [expected_line]
    assert (output / "final-reply.md").read_bytes() == expected_reply


def test_default_audit_keeps_last_assistant_message_with_phases(
    isolated_env: IsolatedEnvironment, tmp_path: Path
) -> None:
    """The default audit still extracts JSON from the last assistant item."""
    started, completed = result_file_turn()
    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        [
            started,
            assistant_message("Earlier answer", phase="final_answer"),
            assistant_message(VALID_RESULT, phase="commentary"),
            completed,
        ],
    )

    assert (code, stdout, stderr) == (0, "connector calls: 0\napprovals_reviewer: None\nresult: valid\n", "")
    assert (output / "final-reply.md").read_bytes() == VALID_RESULT.encode("utf-8")
    assert (output / "result.json").read_bytes() == b'{\n  "status": "ok"\n}'


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("absent", "result file is absent"),
        ("link", "result file is a symbolic link"),
        ("directory", "result file is not a regular file"),
        ("fifo", "result file is not a regular file"),
        ("unreadable", "result file is unreadable"),
        ("stale", "result file is older than the turn"),
        ("later", "result file was written after the turn"),
        ("not-utf8", "result file is not UTF-8"),
        ("not-object", "JSON does not parse: top-level JSON value is not an object"),
        ("duplicate-key", "JSON does not parse: duplicate key 'status'"),
        ("schema-invalid", "status:"),
    ],
)
def test_result_file_refusals(isolated_env: IsolatedEnvironment, tmp_path: Path, case: str, reason: str) -> None:
    """Each check refuses with bit 2 and a reason, even with valid final JSON."""
    started, complete = result_file_turn()
    log, schema, output = prepare_result_audit(tmp_path, [started, assistant_message(VALID_RESULT), complete])
    source = tmp_path / "result-source.json"
    if case == "link":
        target = tmp_path / "regular.json"
        write_result_file(target)
        source.symlink_to(target)
    elif case == "directory":
        source.mkdir()
    elif case == "fifo":
        os.mkfifo(source)
    elif case == "unreadable":
        write_result_file(source)
        source /= "missing.json"
    elif case != "absent":
        data = {
            "not-utf8": b'{"status":"\xff"}',
            "not-object": b"[1]\n",
            "duplicate-key": b'{"status":"ok","status":"ok"}\n',
            "schema-invalid": b' {"status":"generated failure"}\n',
        }.get(case, RESULT_BYTES)
        modified = {
            "stale": RESULT_START_NS - 1_000_001,
            "later": RESULT_END_NS + 1_000_001,
        }.get(case, RESULT_START_NS)
        write_result_file(source, data, modified=modified)

    result = isolated_env.run([PYTHON, "-I", AUDIT, log, "0", schema, output, "--result-file", source])

    assert result.returncode == 2, result.stderr
    assert "result: INVALID: " in result.stdout
    assert reason in result.stdout
    if case == "schema-invalid":
        assert (output / "result.json").read_bytes() == data
        assert f"sha256 {hashlib.sha256(data).hexdigest()}" in result.stdout
    else:
        assert f"result file: {json.dumps(str(source))}; unavailable\n" in result.stdout
        assert not (output / "result.json").exists()


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("missing-start", "missing task_started"),
        ("missing-complete", "missing task_complete"),
        ("bad-start", "unreadable task_started timestamp"),
        ("bad-complete", "unreadable task_complete timestamp"),
        ("wrong-turn", "task_complete turn_id does not match task_started"),
        ("reversed", "task_complete timestamp precedes task_started"),
    ],
)
def test_result_file_requires_own_turn_window(
    isolated_env: IsolatedEnvironment, tmp_path: Path, case: str, reason: str
) -> None:
    """Only a readable, matching start and completion can anchor a result."""
    started, complete = result_file_turn()
    if case == "wrong-turn":
        complete = task_complete("turn-other") | {"timestamp": RESULT_END}
    if case == "reversed":
        complete["timestamp"] = "2039-12-31T23:59:59Z"
    if case == "bad-start":
        started.pop("timestamp")
    if case == "bad-complete":
        complete["timestamp"] = "2040-01-01T00:00:02.456"
    records = [
        *([] if case == "missing-start" else [started]),
        assistant_message(VALID_RESULT),
        *([] if case == "missing-complete" else [complete]),
    ]
    log, schema, output = prepare_result_audit(tmp_path, records)
    source = tmp_path / "source.json"
    write_result_file(source, modified=RESULT_START_NS - 1_000_000)

    result = isolated_env.run([PYTHON, "-I", AUDIT, "--result-file", source, log, "0", schema, output])

    assert result.returncode == 2, result.stderr
    assert f"result: INVALID: {reason}" in result.stdout
    assert not (output / "result.json").exists()


@pytest.mark.parametrize("file_mode", [False, True], ids=["message", "file"])
@pytest.mark.parametrize("log_error", [False, True], ids=["no-result", "log-error"])
def test_audit_clears_stale_result_artifact(
    isolated_env: IsolatedEnvironment, tmp_path: Path, file_mode: bool, log_error: bool
) -> None:
    """Neither a missing result nor a failed log read leaves an earlier artifact."""
    log, schema, output = prepare_result_audit(tmp_path, result_file_turn(), stale_artifact=True)
    if log_error:
        log.unlink()
    options = ["--result-file", str(tmp_path / "absent.json")] if file_mode else []

    result = isolated_env.run([PYTHON, "-I", AUDIT, log, "0", schema, output, *options])

    assert result.returncode == (8 if log_error else 2), result.stderr
    assert not (output / "result.json").exists()


def implementation_result(*, red: object = None) -> dict[str, object]:
    """Build a generated result in the implementation contract's shape."""
    return {
        "schema_version": 1,
        "status": "ready_for_review",
        "work_item": "generated work item",
        "plan_revision": 4,
        "base_commit": "generated-base",
        "commits": [{"role": "single", "sha": "generated-sha", "subject": "generated subject"}],
        "red": red,
        "behaviour": "changed",
        "red_tests_modified_by_green": False,
        "validation_claimed": ["generated validation"],
        "blocked_reason": None,
        "report": "generated report",
    }


def review_result() -> dict[str, object]:
    """Build a generated result in the review contract's shape."""
    return {
        "schema_version": 1,
        "verdict": "approved",
        "reviewed": "generated review",
        "findings": [
            {
                "id": "GENERATED-1",
                "severity": "note",
                "summary": "generated summary",
                "evidence": "generated evidence",
            }
        ],
        "decisions_requested": [],
        "report": "generated report",
    }


@pytest.mark.parametrize(
    ("command", "workdir"),
    [
        ("git add tests/generated.py", "selected"),
        ("git commit -F /tmp/generated-message", "selected"),
        ("git -C selected add tests/generated.py", "elsewhere"),
        ("git -C selected commit -F /tmp/generated-message", "elsewhere"),
    ],
)
def test_allowed_git_escalations_pass(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
    workdir: str,
) -> None:
    """Both supported Git forms are accepted for add and commit only."""
    resolved_command = command.replace("selected", str(isolated_env.repo))
    resolved_workdir = str(isolated_env.repo) if workdir == "selected" else str(tmp_path / workdir)

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_call(resolved_command, resolved_workdir)),
    )

    assert code == 0, stderr
    assert "ESCALATION ok" in stdout
    assert "result: valid" in stdout


@pytest.mark.parametrize(
    ("command", "workdir"),
    [
        ("git status", "selected"),
        ("git add tests/generated.py", "other"),
        ("git -C other add tests/generated.py", "selected"),
        ("git add tests/generated.py && echo forbidden", "selected"),
    ],
    ids=["other-command", "other-workdir", "other-repository", "compound"],
)
def test_forbidden_escalations_set_bit_one(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
    workdir: str,
) -> None:
    """Any command part outside the exact allowlist makes the audit fail."""
    resolved_command = command.replace("other", str(tmp_path / "other"))
    resolved_workdir = str(isolated_env.repo) if workdir == "selected" else str(tmp_path / "other")

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_call(resolved_command, resolved_workdir)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "result: valid" in stdout


def test_extra_allow_requires_full_part_match(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """The per-turn extension cannot authorize a command prefix."""
    environment = {"AUDIT_EXTRA_ALLOW": "echo generated-exact"}
    exact = completed_log(tool_call("echo generated-exact", str(isolated_env.repo)))
    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        exact,
        extra_env=environment,
        name="exact",
    )
    assert code == 0, stderr
    assert "ESCALATION ok" in stdout

    suffix = completed_log(tool_call("echo generated-exact suffix", str(isolated_env.repo)))
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        suffix,
        extra_env=environment,
        name="suffix",
    )
    assert code == 1
    assert "ESCALATION BAD" in stdout


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x\ngit push origin main",
        "git commit -m x\rgit push origin main",
        "git commit -m x | sh",
        "git commit -m x & git push origin main",
        'git commit -m "$(git push origin main)"',
        "git commit -m `git push origin main`",
        "git add . > /tmp/generated",
        "git add . < /tmp/generated",
        "(git add generated)",
        "git commit -m 'unterminated",
        "git commit-tree HEAD^{tree} -m generated",
    ],
    ids=[
        "newline",
        "carriage-return",
        "pipe",
        "background",
        "command-substitution",
        "backtick",
        "output-redirection",
        "input-redirection",
        "parentheses",
        "unterminated-quote",
        "commit-tree",
    ],
)
def test_shell_metacharacter_escalations_are_flagged(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
) -> None:
    """Operators, expansions and unclassifiable shell text fail closed."""
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "git commit {--amend,-F/tmp/generated}",
            id="brace-argument",
        ),
        pytest.param(
            "git commit --am{e,}nd -F /tmp/generated",
            id="brace-inside-option",
        ),
        pytest.param("git commit -F /tmp/generated *", id="star"),
        pytest.param("git commit -F /tmp/generated --amen?", id="question"),
        pytest.param("git commit -F /tmp/generated [generated]", id="bracket"),
        pytest.param("git commit -F /tmp/generated ~", id="tilde"),
    ],
)
def test_unquoted_shell_expansions_are_flagged(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
) -> None:
    """Active brace, pathname and tilde expansions fail closed."""
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout


@pytest.mark.parametrize("option", ["--am=x", "--ame=x", "--amen=x", "--amend=no"])
def test_amend_equals_forms_require_exact_authorization(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    option: str,
) -> None:
    """An equals suffix does not hide an amend option or its prefix."""
    command = f"git commit {option} -F /tmp/generated"
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m '{x} * ? [y] ~'",
        'git commit -m "{x} * ?"',
    ],
    ids=["single-quoted", "double-quoted"],
)
def test_quoted_shell_expansion_characters_remain_literal(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
) -> None:
    """Expansion characters inside quotes remain literal message text."""
    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
    )

    assert code == 0, stderr
    assert "ESCALATION ok" in stdout


def test_amend_equals_form_accepts_exact_authorization(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An exact per-turn exception may authorize an equals-form amend."""
    command = "git commit --amend=no -F /tmp/generated"
    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
        extra_env={"AUDIT_EXTRA_ALLOW": command},
    )

    assert code == 0, stderr
    assert "ESCALATION ok" in stdout


@pytest.mark.parametrize(
    ("separator", "escaped", "expected_code"),
    [
        pytest.param("\n", r"\n", 1, id="line-feed"),
        pytest.param("\u0085", r"\u0085", 0, id="u0085"),
        pytest.param("\u2028", r"\u2028", 0, id="u2028"),
        pytest.param("\u2029", r"\u2029", 0, id="u2029"),
    ],
)
def test_escalation_display_escapes_control_characters(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    separator: str,
    escaped: str,
    expected_code: int,
) -> None:
    """A command cannot forge an extra audit-output line."""
    command = f"git commit -m generated{separator}git push origin main"

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(command, str(isolated_env.repo))),
    )

    assert code == expected_code
    assert f"git commit -m generated{escaped}git push origin main" in stdout
    assert len(stdout.splitlines()) == 4


@pytest.mark.parametrize(
    ("separator", "escaped"),
    [
        pytest.param("\n", r"\n", id="line-feed"),
        pytest.param("\u0085", r"\u0085", id="u0085"),
        pytest.param("\u2028", r"\u2028", id="u2028"),
        pytest.param("\u2029", r"\u2029", id="u2029"),
    ],
)
def test_workdir_display_escapes_control_characters(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    separator: str,
    escaped: str,
) -> None:
    """A workdir cannot forge an extra audit-output line."""
    workdir = f"/generated/project{separator}forged"

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call("git add generated", workdir)),
    )

    assert code == 1
    assert f"[/generated/project{escaped}forged]" in stdout
    assert len(stdout.splitlines()) == 4


@pytest.mark.parametrize(
    ("separator", "escaped"),
    [
        pytest.param("\n", r"\n", id="line-feed"),
        pytest.param("\u0085", r"\u0085", id="u0085"),
        pytest.param("\u2028", r"\u2028", id="u2028"),
        pytest.param("\u2029", r"\u2029", id="u2029"),
    ],
)
def test_turn_error_display_escapes_control_characters(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    separator: str,
    escaped: str,
) -> None:
    """A turn error cannot forge an extra audit-output line."""
    completion = task_complete("turn-audit")
    payload = completion["payload"]
    assert isinstance(payload, dict)
    payload["error"] = {
        "codex_error_info": f"generated-kind{separator}forged-kind",
        "message": f"generated-message{separator}forged-message",
    }

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        [assistant_message(VALID_RESULT), completion],
    )

    assert code == 4
    assert (f"TURN ERROR: generated-kind{escaped}forged-kind: generated-message{escaped}forged-message") in stdout
    assert len(stdout.splitlines()) == 4


@pytest.mark.parametrize(
    "command",
    [
        "git commit --amend -F generated",
        "git commit --am -F generated",
        "git commit --ame -F generated",
        "git commit --amen -F generated",
        "git commit -F generated --amend",
        "git add generated && git commit --amend -F generated",
        "git -C {repo} commit --amend -F generated",
    ],
    ids=["full", "prefix-am", "prefix-ame", "prefix-amen", "after-message", "chain", "explicit-repository"],
)
def test_amend_escalations_require_exact_authorization(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
) -> None:
    """History-rewriting commit forms require a per-turn exception."""
    resolved = command.format(repo=isolated_env.repo)

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(resolved, str(isolated_env.repo))),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout


def test_exact_extra_allow_authorizes_amend_only_without_metacharacters(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """The per-turn exception is exact and never overrides shell safety."""
    command = "git commit --amend -F generated"
    call = completed_log(escalated_function_call(command, str(isolated_env.repo)))

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        call,
        extra_env={"AUDIT_EXTRA_ALLOW": command},
        name="exact-amend",
    )
    assert code == 0, stderr
    assert "ESCALATION ok" in stdout

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        call,
        extra_env={"AUDIT_EXTRA_ALLOW": "git commit --amend -F other"},
        name="wrong-amend",
    )
    assert code == 1
    assert "ESCALATION BAD" in stdout

    unsafe = command + " | sh"
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(unsafe, str(isolated_env.repo))),
        extra_env={"AUDIT_EXTRA_ALLOW": ".*"},
        name="unsafe-amend",
    )
    assert code == 1
    assert "ESCALATION BAD" in stdout


@pytest.mark.parametrize(
    ("command", "workdir"),
    [
        ("git add generated-a generated-b && git commit -F /tmp/generated-message", "repo"),
        ("git -C {repo}/ commit -F generated", "other"),
        ("git commit -m 'text containing | and $HOME'", "repo"),
        ("git commit -m 'text about --amend'", "repo"),
    ],
    ids=["chain", "explicit-repository", "single-quoted-metacharacters", "amend-in-message"],
)
def test_shell_tokenizer_accepts_only_legitimate_forms(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    command: str,
    workdir: str,
) -> None:
    """The allowed grammar retains chains, -C and quoted message text."""
    resolved = command.format(repo=isolated_env.repo)
    resolved_workdir = str(isolated_env.repo) if workdir == "repo" else str(tmp_path / workdir)

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(escalated_function_call(resolved, resolved_workdir)),
    )

    assert code == 0, stderr
    assert "ESCALATION ok" in stdout


@pytest.mark.parametrize("final", ['{"status":"wrong"}', None])
def test_invalid_or_absent_result_sets_bit_two(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    final: str | None,
) -> None:
    """A missing or schema-invalid final object is an audit failure."""
    records = [task_complete("turn-audit")] if final is None else completed_log(final=final)

    code, stdout, _stderr, output = run_audit(isolated_env, tmp_path, records)

    assert code == 2
    assert "result: INVALID:" in stdout
    assert (output / "final-reply.md").read_text(encoding="utf-8") == (final or "")
    assert ((output / "result.json").exists()) is (final is not None)


@pytest.mark.parametrize(
    "final",
    [
        "generated prose\n" + VALID_RESULT,
        VALID_RESULT + "\ngenerated prose",
        "```json\n" + VALID_RESULT + "\n```",
        VALID_RESULT + "\n" + VALID_RESULT,
    ],
    ids=["prose-before", "prose-after", "fence", "two-objects"],
)
def test_result_must_be_exactly_one_json_object(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    final: str,
) -> None:
    """Only surrounding whitespace may accompany the final JSON object."""
    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=final),
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert (output / "final-reply.md").read_text(encoding="utf-8") == final
    assert not (output / "result.json").exists()


@pytest.mark.parametrize(
    ("final", "schema_path"),
    [
        ('{"status":"wrong","status":"ok"}', None),
        (
            json.dumps(review_result()).replace(
                '"severity": "note"',
                '"severity": "wrong", "severity": "note"',
            ),
            REVIEW_SCHEMA,
        ),
    ],
    ids=["top-level", "nested"],
)
def test_result_rejects_duplicate_keys(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    final: str,
    schema_path: Path | None,
) -> None:
    """Duplicate object members cannot be hidden by JSON's last-value behavior."""
    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=final),
        schema_path=schema_path,
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert "duplicate" in stdout
    assert not (output / "result.json").exists()


def test_result_rejects_non_finite_number(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Python's non-standard NaN JSON extension is not part of the contract."""
    final = json.dumps(implementation_result()).replace('"generated report"', "NaN")

    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=final),
        schema_path=IMPLEMENTATION_SCHEMA,
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert "NaN" in stdout
    assert not (output / "result.json").exists()


@pytest.mark.parametrize(
    "final",
    [
        '{"status":' + "[" * 200_000 + "null" + "]" * 200_000 + "}",
        '{"status":' + "9" * 5_000 + "}",
    ],
    ids=["deep-nesting", "integer-limit"],
)
def test_result_parser_failures_set_bit_two(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    final: str,
) -> None:
    """Parser resource-limit failures remain invalid results rather than crashes."""
    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=final),
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert "parse" in stdout.lower()
    assert "Traceback" not in stderr
    assert not (output / "result.json").exists()


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"plan_revision": "four"}, "plan_revision"),
        ({"commits": [7]}, "commits[0]"),
        (
            {
                "red": {
                    "runner": "pytest",
                    "selectors": [],
                    "expected_failing": [],
                }
            },
            "red.failure_kind",
        ),
        ({"red": "not an object"}, "red"),
        ({"plan_revision": True}, "plan_revision"),
    ],
    ids=["top-level", "array-item", "missing-nested-key", "any-of-type", "bool-is-not-integer"],
)
def test_result_validates_types_and_required_fields_recursively(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    change: dict[str, object],
    path: str,
) -> None:
    """Types, array items and required properties are enforced at every depth."""
    final_result = implementation_result()
    final_result.update(change)

    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=json.dumps(final_result)),
        schema_path=IMPLEMENTATION_SCHEMA,
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert path in stdout
    assert (output / "result.json").exists()


def test_result_validates_nested_enum_and_additional_properties(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Nested enum and object-boundary errors share the result's single line."""
    final_result = review_result()
    findings = final_result["findings"]
    assert isinstance(findings, list)
    finding = findings[0]
    assert isinstance(finding, dict)
    finding["severity"] = "generated-invalid"
    finding["generated_extra"] = True

    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=json.dumps(final_result)),
        schema_path=REVIEW_SCHEMA,
    )

    result_line = next(line for line in stdout.splitlines() if line.startswith("result:"))
    assert code == 2
    assert "findings[0].severity" in result_line
    assert "findings[0].generated_extra" in result_line
    assert "; " in result_line
    assert (output / "result.json").exists()


def test_schema_error_order_does_not_depend_on_hash_seed(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Set-derived validation errors have one stable audit representation."""
    schema = tmp_path / "additional-properties-schema.json"
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"status": {"enum": ["ok"]}},
                "additionalProperties": False,
            }
        ),
        encoding="utf-8",
    )
    final = json.dumps(
        {
            "status": "ok",
            "generated_alpha": 1,
            "generated_bravo": 2,
            "generated_charlie": 3,
            "generated_delta": 4,
            "generated_echo": 5,
            "generated_foxtrot": 6,
        }
    )
    result_lines = []
    for seed in ("1", "2"):
        code, stdout, stderr, _output = run_audit(
            isolated_env,
            tmp_path,
            completed_log(final=final),
            extra_env={"PYTHONHASHSEED": seed},
            name=f"hash-seed-{seed}",
            schema_path=schema,
        )
        assert code == 2, stderr
        result_lines.append(next(line for line in stdout.splitlines() if line.startswith("result:")))

    assert result_lines[0] == result_lines[1]


def test_result_refuses_an_unsupported_schema_keyword(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A schema extension cannot silently weaken the audit's validation."""
    schema = tmp_path / "unsupported-schema.json"
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "required": ["status"],
                "properties": {
                    "status": {"type": "string", "minimum": 1},
                },
                "additionalProperties": False,
            }
        ),
        encoding="utf-8",
    )

    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(),
        schema_path=schema,
    )

    assert code == 2
    assert "result: INVALID:" in stdout
    assert "minimum" in stdout
    assert "properties.status" in stdout
    assert (output / "result.json").exists()


def test_schema_and_final_message_errors_are_reported_together(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Schema preflight is independent of whether the final message parses."""
    schema = tmp_path / "unsupported-and-invalid-schema.json"
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"status": {"type": "string", "minimum": 1}},
            }
        ),
        encoding="utf-8",
    )

    code, stdout, _stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final="generated non-JSON final message"),
        schema_path=schema,
    )

    result_line = next(line for line in stdout.splitlines() if line.startswith("result:"))
    assert code == 2
    assert "minimum" in result_line
    assert "properties.status" in result_line
    assert "JSON does not parse" in result_line
    assert "; " in result_line
    assert not (output / "result.json").exists()


@pytest.mark.parametrize(
    ("schema_path", "final_result"),
    [
        (IMPLEMENTATION_SCHEMA, implementation_result()),
        (
            IMPLEMENTATION_SCHEMA,
            implementation_result(
                red={
                    "runner": "pytest",
                    "selectors": ["tests/test_generated.py::test_generated"],
                    "expected_failing": ["tests/test_generated.py::test_generated"],
                    "failure_kind": "exception",
                }
            ),
        ),
        (REVIEW_SCHEMA, review_result()),
    ],
    ids=["implementation-red-null", "implementation-red-exception", "review"],
)
def test_shipped_schemas_accept_valid_results(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    schema_path: Path,
    final_result: dict[str, object],
) -> None:
    """Both shipped recursive contracts accept their complete valid shapes."""
    final = " \n" + json.dumps(final_result) + "\n\t"

    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(final=final),
        schema_path=schema_path,
    )

    assert code == 0, stderr
    assert "result: valid" in stdout
    assert json.loads((output / "result.json").read_text(encoding="utf-8")) == final_result


def test_escalation_and_result_bits_combine(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Independent escalation and result failures produce status three."""
    records = completed_log(tool_call("git status", str(isolated_env.repo)), final='{"status":"wrong"}')

    code, stdout, _stderr, _output = run_audit(isolated_env, tmp_path, records)

    assert code == 3
    assert "ESCALATION BAD" in stdout
    assert "result: INVALID:" in stdout


def test_extracts_last_message_honors_start_line_and_prints_reviewer(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Only the selected turn is audited, and its last assistant message is saved."""
    ignored = tool_call("git status", str(tmp_path / "forbidden"))
    records = [
        ignored,
        record("turn_context", {"approvals_reviewer": "generated-reviewer"}),
        tool_call("git add tests/generated.py", str(isolated_env.repo)),
        assistant_message("draft"),
        assistant_message([{"text": VALID_RESULT}]),
        task_complete("turn-audit"),
    ]

    code, stdout, stderr, output = run_audit(isolated_env, tmp_path, records, start=1)

    assert code == 0, stderr
    assert stdout.count("ESCALATION") == 1
    assert "ESCALATION ok" in stdout
    assert "approvals_reviewer: generated-reviewer" in stdout
    assert (output / "final-reply.md").read_text(encoding="utf-8") == VALID_RESULT
    assert json.loads((output / "result.json").read_text(encoding="utf-8")) == {"status": "ok"}


def test_compactions_are_reported_within_selected_turn(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Only compacted records inside the selected completed turn are reported."""
    records = [
        record("compacted", {"generated": "before"}),
        record("compacted", {"generated": "first"}),
        assistant_message(VALID_RESULT),
        record("compacted", {"generated": "second"}),
        task_complete("turn-audit"),
        record("compacted", {"generated": "after"}),
    ]

    code, stdout, stderr, _output = run_audit(isolated_env, tmp_path, records, start=1)

    assert code == 0, stderr
    assert [line for line in stdout.splitlines() if line.startswith("COMPACTION")] == [
        "COMPACTION at line 2 (03:04:05)",
        "COMPACTION at line 4 (03:04:05)",
    ]


def test_compaction_is_preserved_before_later_log_error(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A later malformed record does not erase an established compaction fact."""
    compacted = json.dumps(record("compacted", {"generated": "before-error"}))

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        [],
        log_text=f"{compacted}\n{{not JSON}}\n",
    )

    assert code == 8
    assert stdout.startswith("COMPACTION at line 1 (03:04:05)\nLOG ERROR: ")
    assert "Traceback" not in stderr


@pytest.mark.parametrize(
    "separator",
    [
        pytest.param("\u0085", id="u0085"),
        pytest.param("\u2028", id="u2028"),
        pytest.param("\u2029", id="u2029"),
    ],
)
def test_raw_json_line_separators_preserve_physical_start_line(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    separator: str,
) -> None:
    """START_LINE counts LF-delimited records, not Unicode separators."""
    ignored = record("response_item", {"type": "message", "content": f"before{separator}after"})
    selected = completed_log(final=VALID_RESULT)
    log_text = json.dumps(ignored, ensure_ascii=False) + "\n"
    log_text += "".join(f"{json.dumps(item)}\n" for item in selected)

    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        [],
        start=1,
        log_text=log_text,
    )

    assert code == 0, stderr
    assert "Traceback" not in stderr
    assert "result: valid" in stdout
    assert json.loads((output / "result.json").read_text(encoding="utf-8")) == {"status": "ok"}


@pytest.mark.parametrize(
    ("invalid_record", "message"),
    [
        ("\n", "malformed JSON"),
        ("{not JSON}\n", "malformed JSON"),
        ("[]\n", "not an object"),
        ('{"type":"response_item"}', "incomplete last line"),
    ],
    ids=["blank", "malformed", "non-object", "incomplete-before-completion"],
)
def test_log_errors_set_bit_eight_without_traceback(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    invalid_record: str,
    message: str,
) -> None:
    """A consumed invalid LF record is one explicit log error."""
    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        [],
        log_text=invalid_record,
    )

    assert code == 8
    assert stdout.startswith("LOG ERROR: ")
    assert stdout.count("\n") == 1
    assert message in stdout
    assert "Traceback" not in stderr
    assert not (output / "final-reply.md").exists()
    assert not (output / "result.json").exists()


def test_unreadable_log_sets_bit_eight_without_traceback(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An unreadable rollout path is reported as a log error."""
    log = tmp_path / "missing.jsonl"
    output = tmp_path / "missing-output"
    output.mkdir()
    schema = tmp_path / "missing-schema.json"
    write_schema(schema)

    result = isolated_env.run([PYTHON, "-I", AUDIT, log, "0", schema, output])

    assert result.returncode == 8
    assert result.stdout.startswith("LOG ERROR: ")
    assert result.stdout.count("\n") == 1
    assert "cannot read" in result.stdout
    assert "Traceback" not in result.stderr
    assert not (output / "final-reply.md").exists()
    assert not (output / "result.json").exists()


def test_log_error_combines_only_with_established_escalation_bit(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A prior forbidden escalation survives a later consumed log error."""
    forbidden = tool_call("git status", str(isolated_env.repo))
    log_text = f"{json.dumps(forbidden)}\n{{not JSON}}\n"

    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        [],
        log_text=log_text,
    )

    assert code == 9
    assert stdout.count("ESCALATION BAD") == 1
    assert stdout.count("LOG ERROR: ") == 1
    assert "result:" not in stdout
    assert "TURN ERROR:" not in stdout
    assert "Traceback" not in stderr
    assert not (output / "final-reply.md").exists()
    assert not (output / "result.json").exists()


def test_incomplete_later_turn_after_own_completion_is_ignored(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """The lazy audit stops before an incomplete later turn (non-RED guard)."""
    log_text = "".join(f"{json.dumps(item)}\n" for item in completed_log())
    log_text += '{"type":"response_item"'

    code, stdout, stderr, output = run_audit(
        isolated_env,
        tmp_path,
        [],
        log_text=log_text,
    )

    assert code == 0, stderr
    assert "Traceback" not in stderr
    assert "result: valid" in stdout
    assert json.loads((output / "result.json").read_text(encoding="utf-8")) == {"status": "ok"}


def connector_event(phase: str = "end", *, turn_id: str | None = "turn-audit", **fields: object) -> dict[str, object]:
    """Generate an event with the runtime's connector-call envelope."""
    payload: dict[str, object] = {
        "type": f"mcp_tool_call_{phase}",
        "call_id": "example-call",
        "invocation": {"server": "example_server", "tool": "example.tool"},
        "read_only_hint": True,
    }
    if turn_id is not None:
        payload["turn_id"] = turn_id
    return record("event_msg", payload | fields)


EXAMPLE_CONNECTOR = 'server="example_server" tool="example.tool" read_only_hint=true call_id="example-call"'


@pytest.mark.parametrize(
    ("records", "count", "facts"),
    [
        pytest.param([], 0, [], id="none"),
        pytest.param([connector_event()], 1, [f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}"], id="end-only"),
        pytest.param(
            [connector_event("begin"), connector_event()],
            1,
            [f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}"],
            id="paired",
        ),
        pytest.param(
            [connector_event("begin", read_only_hint=None), connector_event()],
            1,
            [f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}"],
            id="end-supplies-hint",
        ),
        pytest.param(
            [connector_event(turn_id="turn-earlier"), connector_event(turn_id="turn-later")],
            0,
            [],
            id="other-turn-ids",
        ),
        pytest.param(
            [connector_event(turn_id=None)],
            1,
            [f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}"],
            id="no-turn-id-inside",
        ),
        pytest.param(
            [
                record(
                    "response_item",
                    {
                        "type": "function_call",
                        "name": "mcp__example_server__example_tool",
                        "call_id": "example-direct",
                        "arguments": "{}",
                    },
                )
            ],
            1,
            [
                'CONNECTOR CALL at line 2: server="example_server" tool="example_tool" '
                'read_only_hint=unknown call_id="example-direct"'
            ],
            id="direct",
        ),
        pytest.param(
            [
                connector_event(invocation=None),
                connector_event(invocation={"server": "example_server"}, call_id="example-second"),
                connector_event(invocation={"tool": "example.tool"}, call_id="example-third"),
            ],
            3,
            [
                'CONNECTOR CALL at line 2: server=null tool=null read_only_hint=true call_id="example-call" '
                "missing=invocation.server,invocation.tool",
                'CONNECTOR CALL at line 3: server="example_server" tool=null read_only_hint=true '
                'call_id="example-second" missing=invocation.tool',
                'CONNECTOR CALL at line 4: server=null tool="example.tool" read_only_hint=true '
                'call_id="example-third" missing=invocation.server',
            ],
            id="malformed-invocations",
        ),
        pytest.param(
            [connector_event("begin", invocation=None), connector_event()],
            1,
            [f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR} missing=invocation.server,invocation.tool"],
            id="malformed-paired",
        ),
        pytest.param(
            [connector_event("begin", call_id=None, read_only_hint=False), connector_event(call_id=None)],
            2,
            [
                'CONNECTOR CALL at line 2: server="example_server" tool="example.tool" '
                "read_only_hint=false call_id=null",
                'CONNECTOR CALL at line 3: server="example_server" tool="example.tool" '
                "read_only_hint=true call_id=null",
            ],
            id="missing-call-ids",
        ),
        pytest.param(
            [
                tool_input('text("mcp__example_server__example_tool", "mcp__example_server__example_tool")'),
                function_call({"literal": "mcp__example_server__other_tool"}),
                assistant_message("mcp__example_server__message_only"),
            ],
            0,
            [
                "CONNECTOR MENTION at line 2: mcp__example_server__example_tool",
                "CONNECTOR MENTION at line 3: mcp__example_server__other_tool",
            ],
            id="mentions-only",
        ),
    ],
)
def test_audit_connector_facts(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    records: list[dict[str, object]],
    count: int,
    facts: list[str],
) -> None:
    """Only recorded calls contribute bit 32, including malformed runtime events."""
    code, stdout, stderr, _output = run_audit(
        isolated_env, tmp_path, completed_log(task_started("turn-audit"), *records)
    )

    assert code == (32 if count else 0), (stdout, stderr)
    assert [line for line in stdout.splitlines() if line.startswith("CONNECTOR ")] == facts
    assert f"connector calls: {count}\n" in stdout
    assert "result: valid\n" in stdout


def test_connector_attribution_uses_physical_turn_window(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """A missing turn ID needs the selected turn's actual start and completion."""
    records = [
        task_started("turn-earlier"),
        connector_event(turn_id="turn-earlier"),
        task_complete("turn-earlier"),
        connector_event(turn_id=None),
        task_started("turn-audit"),
        task_complete("turn-stray"),
        connector_event(turn_id=None),
        assistant_message(VALID_RESULT),
        task_complete("turn-audit"),
        connector_event(turn_id=None),
        task_started("turn-later"),
        connector_event(turn_id="turn-later"),
        task_complete("turn-later"),
    ]
    code, stdout, stderr, _output = run_audit(isolated_env, tmp_path, records, start=3)

    assert code == 32, (stdout, stderr)
    assert [line for line in stdout.splitlines() if line.startswith("CONNECTOR ")] == [
        f"CONNECTOR CALL at line 7: {EXAMPLE_CONNECTOR}"
    ]
    assert "connector calls: 1\n" in stdout
    assert "result: valid\n" in stdout


def test_connector_bit_combines_with_forbidden_escalation(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    records = completed_log(
        task_started("turn-audit"), connector_event(), tool_call("git status", str(isolated_env.repo))
    )
    code, stdout, stderr, _output = run_audit(isolated_env, tmp_path, records)

    assert code == 33, (stdout, stderr)
    assert "ESCALATION BAD" in stdout
    assert f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}\n" in stdout
    assert "connector calls: 1\n" in stdout


def test_connector_facts_survive_a_later_log_error(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    records = [
        task_started("turn-audit"),
        connector_event(),
        tool_input('"mcp__example_server__other_tool"'),
        tool_call("git status", str(isolated_env.repo)),
    ]
    log_text = "".join(f"{json.dumps(item)}\n" for item in records) + "{not JSON}\n"
    code, stdout, stderr, output = run_audit(isolated_env, tmp_path, [], log_text=log_text)

    assert code == 41, (stdout, stderr)
    assert "ESCALATION BAD" in stdout
    assert stdout.splitlines()[-3:-1] == [
        f"CONNECTOR CALL at line 2: {EXAMPLE_CONNECTOR}",
        "CONNECTOR MENTION at line 3: mcp__example_server__other_tool",
    ]
    assert stdout.splitlines()[-1].startswith("LOG ERROR: ")
    assert stdout.count("LOG ERROR: ") == 1
    assert "connector calls:" not in stdout
    assert not (output / "final-reply.md").exists()
    assert not (output / "result.json").exists()


def test_template_literal_cannot_hide_real_forbidden_escalation(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An unclosed example inside a template does not absorb an executed call."""
    source = (
        "const patch = `generated fixture: "
        + 'exec_command({cmd:"git add generated",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"`;'
        + "\nawait tools.exec_command("
        + '{cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "git push origin main" in stdout
    assert "git add generated" not in stdout


def test_escalation_example_inside_patch_string_is_not_executed(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A complete escalation-shaped fixture inside a string is ignored."""
    example = (
        'exec_command({cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"})'
    )
    source = "const patch = " + json.dumps("*** Begin Patch\n+" + example + "\n*** End Patch") + ";"

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 0, stderr
    assert "ESCALATION" not in stdout


def test_two_executed_escalations_are_reported_independently(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An allowed first call cannot conceal a forbidden second call."""
    source = (
        'await tools.exec_command({cmd:"git add generated",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
        + '\nawait tools.exec_command({cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert stdout.count("ESCALATION") == 2
    assert "ESCALATION ok" in stdout
    assert "ESCALATION BAD" in stdout
    assert "git add generated" in stdout
    assert "git push origin main" in stdout


@pytest.mark.parametrize(
    "argument",
    ["options", "JSON.parse(generatedPayload)"],
    ids=["variable", "json-parse"],
)
def test_nonliteral_exec_argument_needs_inspection(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    argument: str,
) -> None:
    """An escalation marker plus a computed argument is always ambiguous."""
    source = (
        'const options = {cmd:"git add generated",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"};\n'
        + f"await tools.exec_command({argument});"
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "needs inspection" in stdout


def test_escalation_marker_inside_comment_is_ignored(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Commented example text does not turn a normal call into an escalation."""
    source = (
        '// tools.exec_command({cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"})\n'
        + 'await tools.exec_command({cmd:"git status",workdir:"'
        + str(isolated_env.repo)
        + '"});'
    )

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 0, stderr
    assert "ESCALATION" not in stdout


def test_nonliteral_command_needs_inspection(isolated_env: IsolatedEnvironment, tmp_path: Path) -> None:
    """Even an executed literal object is ambiguous when cmd is computed."""
    source = (
        'await tools.exec_command({cmd:generatedCommand,workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "needs inspection" in stdout


@pytest.mark.parametrize(
    ("property_name", "value"),
    [("workdir", "generatedWorkdir"), ("sandbox_permissions", "generatedPermission")],
)
def test_other_nonliteral_escalation_properties_need_inspection(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    property_name: str,
    value: str,
) -> None:
    """Workdir and permission are subject to the same literal-only rule as cmd."""
    properties = {
        "cmd": '"git add generated"',
        "workdir": f'"{isolated_env.repo}"',
        "sandbox_permissions": '"require_escalated"',
    }
    properties[property_name] = value
    source = "await tools.exec_command({" + ",".join(f"{key}:{item}" for key, item in properties.items()) + "});"

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert f"{property_name} value is not a plain string literal" in stdout
    assert "needs inspection" in stdout


@pytest.mark.parametrize(
    "source",
    [
        "const require_escalated = generatedPermission;",
        'await tools.exec_command({...generatedOptions,sandbox_permissions:"require_escalated"});',
    ],
    ids=["bare-marker", "unrecognized-object"],
)
def test_other_ambiguous_source_needs_inspection(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    source: str,
) -> None:
    """In-scope markers and unrecognized object syntax fail closed."""
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "needs inspection" in stdout


@pytest.mark.parametrize(
    "source",
    ['const generated = "unterminated', "const generated = `${computedValue}`;"],
    ids=["unterminated-string", "template-interpolation"],
)
def test_ambiguous_source_without_escalation_marker_is_out_of_scope(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    source: str,
) -> None:
    """Source without a literal escalation marker needs no inspection."""
    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 0, stderr
    assert "ESCALATION" not in stdout


def test_function_call_arguments_are_handled_structurally(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """JSON function-call arguments retain independent allowlist decisions."""
    common = {"workdir": str(isolated_env.repo), "sandbox_permissions": "require_escalated"}
    records = completed_log(
        function_call(common | {"cmd": "git add generated"}),
        function_call(common | {"cmd": "git push origin main"}),
    )

    code, stdout, _stderr, _output = run_audit(isolated_env, tmp_path, records)

    assert code == 1
    assert stdout.count("ESCALATION") == 2
    assert "ESCALATION ok" in stdout
    assert "ESCALATION BAD" in stdout
    assert "git push origin main" in stdout


def test_malformed_function_call_arguments_need_inspection(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A function call that is not valid JSON cannot be silently ignored."""
    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(function_call("{not JSON")),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "function_call arguments are not JSON" in stdout
    assert "needs inspection" in stdout


@pytest.mark.parametrize("pattern", ["`", '"'], ids=["backtick", "quote"])
def test_regex_literal_does_not_hide_real_escalation(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
    pattern: str,
) -> None:
    """Regex contents cannot be mistaken for string or template delimiters."""
    regex = f"/{pattern}/g"
    source = (
        f'const before = generated.replace({regex}, "");\n'
        + 'await tools.exec_command({cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});\n'
        + f'const after = generated.replace({regex}, "");'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "git push origin main" in stdout


def test_division_next_to_real_escalation_is_not_a_regex(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """A slash after an identifier retains division semantics."""
    source = (
        "const ratio = numerator / denominator;\n"
        + 'await tools.exec_command({cmd:"git push origin main",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "git push origin main" in stdout


def test_non_escalated_loop_with_interpolation_is_out_of_scope(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Ordinary computed commands do not require escalation inspection."""
    source = (
        "for (const generatedCommand of commands) {\n"
        "  const label = `running ${generatedCommand}`;\n"
        + '  await tools.exec_command({cmd:generatedCommand,workdir:"'
        + str(isolated_env.repo)
        + '"});\n}'
    )

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 0, stderr
    assert "ESCALATION" not in stdout


def test_escalated_template_command_with_interpolation_needs_inspection(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """An escalated cmd must remain a plain string rather than a template."""
    source = (
        'await tools.exec_command({cmd:`git ${generatedAction}`,workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, _stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 1
    assert "ESCALATION BAD" in stdout
    assert "needs inspection" in stdout


def test_unrelated_interpolation_in_scoped_source_is_parsed(
    isolated_env: IsolatedEnvironment,
    tmp_path: Path,
) -> None:
    """Executed interpolation away from the call does not make a literal escalation ambiguous."""
    source = (
        "const label = `generated ${name.toUpperCase()}`;\n"
        + 'await tools.exec_command({cmd:"git add generated",workdir:"'
        + str(isolated_env.repo)
        + '",sandbox_permissions:"require_escalated"});'
    )

    code, stdout, stderr, _output = run_audit(
        isolated_env,
        tmp_path,
        completed_log(tool_input(source)),
    )

    assert code == 0, stderr
    assert "ESCALATION ok" in stdout
    assert "ESCALATION BAD" not in stdout
