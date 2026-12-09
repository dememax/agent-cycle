#!/usr/bin/env python3.14
# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Post-turn audit of escalations, connector calls and the JSON result — agent-cycle project
"""Audit one queued turn of the visible Codex thread.

Usage: audit-turn.py [--result-file PATH] THREAD_LOG START_LINE SCHEMA OUT_DIR

Reads the rollout log from START_LINE, and:
- reports every top-level ``compacted`` record through this turn's own
  ``task_complete``;
- lists every escalated command (sandbox_permissions: require_escalated) and
  flags any that is not `git add` / `git commit` inside the selected
  profile's repository;
- lists and counts runtime-recorded connector calls, including direct tool
  calls with an ``mcp__`` name. Literal identifiers in tool-call input or
  arguments are listed as mentions and do not affect status;
- by default, saves the turn's last assistant message regardless of phase
  to OUT_DIR/final-reply.md and, if it parses as one strict JSON object, to
  OUT_DIR/result.json, then validates it recursively against the supported
  subset of the selected schema.

With --result-file PATH, an absolute path supplied before queueing, audit
reads the result from a regular file opened without following a final
symlink. Its modification time must fall between the selected turn's start
and completion, allowing one millisecond at each bound for log precision.
Audit copies the strict JSON object's original bytes to OUT_DIR/result.json
and reports the source, size and SHA-256. It saves the last assistant item
whose phase is final_answer and reports its presence and byte size. If
every assistant item lacks a phase field, it uses the last assistant item.
If phases exist without a final_answer, it saves an empty reply and reports
the answer absent. A run without a new result artifact clears any earlier
OUT_DIR/result.json.
The option may appear anywhere among the operands.
Malformed operands are a one-line usage error with status 16. A selected
project-profile configuration error has the established status 2. Otherwise,
exit status is a bit set: 1 escalation outside the allowlist, 2 result invalid,
4 the turn ended on an error (e.g. usage_limit_exceeded), 8 log error,
32 a recorded connector call (including one with missing invocation
fields). Zero is clean. On a log error, established connector lines and
their status bit survive, without a final count.

Custom-tool source is inspected only when its raw text contains
``sandbox_permissions`` or ``require_escalated``. This matches the tool-call
protocol's literal property names; a deliberately concatenated or encoded key
is outside the audit's detectable scope and must not be used.
The audit cannot see a connector call the runtime does not record.
"""

import errno
import hashlib
import json
import os
import re
import shlex
import stat
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codexlog
import result_schema

USAGE = (
    "audit-turn: usage error: {detail}; usage: audit-turn.py [--result-file PATH] THREAD_LOG START_LINE SCHEMA OUT_DIR"
)


def parse_arguments(arguments: list[str]) -> tuple[str, int, str, str, Path | None]:
    """Parse the optional absolute result path and four operands before any input access."""
    operands: list[str] = []
    result_source = None
    tokens = iter(arguments)
    for argument in tokens:
        if argument != "--result-file":
            operands.append(argument)
            continue
        if result_source is not None:
            raise ValueError("--result-file specified more than once")
        value = next(tokens, None)
        if value is None or value.startswith("--"):
            raise ValueError("--result-file requires PATH")
        if not value:
            raise ValueError("--result-file requires a non-empty PATH")
        result_source = Path(value)
        if not result_source.is_absolute():
            raise ValueError("--result-file requires an absolute PATH")
    if len(operands) != 4:
        raise ValueError(f"expected 4 operands, got {len(operands)}")
    log, start_text, schema_path, out = operands
    try:
        start = int(start_text)
    except ValueError:
        raise ValueError(f"START_LINE is not an integer: {start_text!r}") from None
    return log, start, schema_path, out, result_source


try:
    log, start, schema_path, out, result_source = parse_arguments(sys.argv[1:])
except ValueError as error:
    print(USAGE.format(detail=error), file=sys.stderr)
    sys.exit(16)

try:
    PROFILE = codexlog.load_project_profile()
except codexlog.ProfileError as error:
    print(f"audit-turn: configuration error: {error}", file=sys.stderr)
    sys.exit(2)

REPO = str(PROFILE.repository)
# A per-turn extension, decided by the user for one turn only, passed as a
# regular expression in AUDIT_EXTRA_ALLOW (e.g. the prescribed release tag).
EXTRA = re.compile(os.environ["AUDIT_EXTRA_ALLOW"]) if os.environ.get("AUDIT_EXTRA_ALLOW") else None


class ParseFailure(ValueError):
    """Source cannot be classified without guessing whether it escalates."""


Token = tuple[str, str, int]
Escalation = tuple[str, str]
ShellCommand = tuple[str, list[str]]


class ShellParseFailure(ValueError):
    """Escalated shell text is outside the deliberately small grammar."""


def shell_commands(command: str) -> list[ShellCommand]:
    """Split and tokenize safe simple commands without executing expansions."""
    parts: list[str] = []
    start = 0
    index = 0
    quote: str | None = None
    while index < len(command):
        character = command[index]
        if quote == "'":
            if character == "'":
                quote = None
            index += 1
            continue
        if character in "$`":
            raise ShellParseFailure("shell expansion")
        if quote == '"':
            if character == '"':
                quote = None
                index += 1
            elif character == "\\":
                if index + 1 >= len(command) or command[index + 1] in "\r\n$`":
                    raise ShellParseFailure("unsafe or incomplete escape")
                index += 2
            else:
                index += 1
            continue
        if character in "'\"":
            quote = character
            index += 1
        elif character in "\r\n":
            raise ShellParseFailure("control character")
        elif character == "\\":
            if index + 1 >= len(command) or command[index + 1] in "\r\n$`":
                raise ShellParseFailure("unsafe or incomplete escape")
            index += 2
        elif character in "{}*?[~":
            raise ShellParseFailure("shell expansion")
        elif command.startswith(("&&", "||"), index):
            part = command[start:index].strip()
            if not part:
                raise ShellParseFailure("empty simple command")
            parts.append(part)
            index += 2
            start = index
        elif character == ";":
            part = command[start:index].strip()
            if not part:
                raise ShellParseFailure("empty simple command")
            parts.append(part)
            index += 1
            start = index
        elif character in "|&<>()":
            raise ShellParseFailure("unsupported shell operator")
        else:
            index += 1
    if quote is not None:
        raise ShellParseFailure("unterminated quote")
    part = command[start:].strip()
    if not part:
        raise ShellParseFailure("empty simple command")
    parts.append(part)

    commands: list[ShellCommand] = []
    for part in parts:
        try:
            arguments = shlex.split(part, comments=False, posix=True)
        except ValueError as error:
            raise ShellParseFailure(str(error)) from error
        if not arguments:
            raise ShellParseFailure("empty simple command")
        commands.append((part, arguments))
    return commands


def selects_repository(arguments: list[str]) -> bool:
    """Return whether a tokenized Git command explicitly selects this repository."""
    return len(arguments) >= 3 and arguments[0] == "git" and arguments[1] == "-C" and arguments[2] in (REPO, f"{REPO}/")


def simple_command_allowed(text: str, arguments: list[str], *, in_repo: bool) -> bool:
    """Apply the exact escalation grammar to one tokenized simple command."""
    explicit_repository = selects_repository(arguments)
    if not in_repo and not explicit_repository:
        return False
    if EXTRA and EXTRA.fullmatch(text):
        return True
    index = 1
    if not arguments or arguments[0] != "git":
        return False
    if len(arguments) > 1 and arguments[1] == "-C":
        if not explicit_repository:
            return False
        index = 3
    if len(arguments) <= index + 1 or arguments[index] not in ("add", "commit"):
        return False
    return arguments[index] != "commit" or not any(
        argument.partition("=")[0] in ("--am", "--ame", "--amen", "--amend") for argument in arguments[index + 1 :]
    )


def escalation_allowed(command: str, workdir: str) -> bool:
    """Fail closed unless every shell command is safe and explicitly allowed."""
    try:
        commands = shell_commands(command)
    except ShellParseFailure:
        return False
    in_repo = workdir.rstrip("/") == REPO
    return all(simple_command_allowed(text, arguments, in_repo=in_repo) for text, arguments in commands)


def display_command(command: str) -> str:
    """Escape controls so one escalation always occupies one output line."""
    displayed = json.dumps(command, ensure_ascii=False)[1:-1]
    return displayed.translate({0x85: r"\u0085", 0x2028: r"\u2028", 0x2029: r"\u2029"})


def read_string(source: str, start: int, quote: str) -> tuple[str, int]:
    """Read one plain JavaScript string literal."""
    value: list[str] = []
    index = start + 1
    escapes = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "0": "\0"}
    while index < len(source):
        character = source[index]
        if character == quote:
            return "".join(value), index + 1
        if character in "\r\n":
            raise ParseFailure("unterminated string literal")
        if character != "\\":
            value.append(character)
            index += 1
            continue
        index += 1
        if index >= len(source):
            raise ParseFailure("unterminated string literal")
        escaped = source[index]
        if escaped in "\r\n":
            if escaped == "\r" and index + 1 < len(source) and source[index + 1] == "\n":
                index += 1
        elif escaped == "u":
            digits = source[index + 1 : index + 5]
            if len(digits) != 4 or not all(character in "0123456789abcdefABCDEF" for character in digits):
                raise ParseFailure("unrecognized Unicode escape")
            value.append(chr(int(digits, 16)))
            index += 4
        elif escaped == "x":
            digits = source[index + 1 : index + 3]
            if len(digits) != 2 or not all(character in "0123456789abcdefABCDEF" for character in digits):
                raise ParseFailure("unrecognized hexadecimal escape")
            value.append(chr(int(digits, 16)))
            index += 2
        else:
            value.append(escapes.get(escaped, escaped))
        index += 1
    raise ParseFailure("unterminated string literal")


def read_regex(source: str, start: int) -> int:
    """Read a JavaScript regular-expression literal and its flags."""
    index = start + 1
    in_class = False
    while index < len(source):
        character = source[index]
        if character in "\r\n":
            raise ParseFailure("unterminated regular-expression literal")
        if character == "\\":
            index += 2
        elif character == "[":
            in_class = True
            index += 1
        elif character == "]" and in_class:
            in_class = False
            index += 1
        elif character == "/" and not in_class:
            index += 1
            while index < len(source) and source[index].isalpha():
                index += 1
            return index
        else:
            index += 1
    raise ParseFailure("unterminated regular-expression literal")


def expression_can_start(items: list[Token]) -> bool:
    """Return whether a slash at this point starts an expression."""
    if not items:
        return True
    kind, value, _position = items[-1]
    if kind in ("string", "number", "regex", "template"):
        return False
    if kind == "identifier":
        return value in {
            "await",
            "case",
            "delete",
            "do",
            "else",
            "in",
            "new",
            "of",
            "return",
            "throw",
            "typeof",
            "void",
            "yield",
        }
    if value in (")", "]", "++", "--"):
        return False
    if value == "}":
        raise ParseFailure("slash after a closing brace is ambiguous")
    return True


def read_template(source: str, start: int) -> tuple[list[Token], int]:
    """Read template text and tokenize each executed interpolation."""
    executed: list[Token] = []
    index = start + 1
    while index < len(source):
        if source[index] == "`":
            return executed, index + 1
        if source.startswith("${", index):
            interpolation, index = token_segment(source, index + 2, stop_at_brace=True)
            executed.extend(interpolation)
        elif source[index] == "\\":
            index += 2
        else:
            index += 1
    raise ParseFailure("unterminated template literal")


def token_segment(source: str, start: int = 0, *, stop_at_brace: bool = False) -> tuple[list[Token], int]:
    """Tokenize source, optionally stopping at a template interpolation's brace."""
    out: list[Token] = []
    index = start
    brace_depth = 0
    while index < len(source):
        character = source[index]
        if character.isspace():
            index += 1
        elif source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline < 0 else newline + 1
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            if end < 0:
                raise ParseFailure("unterminated block comment")
            index = end + 2
        elif character in "\"'":
            value, end = read_string(source, index, character)
            out.append(("string", value, index))
            index = end
        elif character == "`":
            executed, end = read_template(source, index)
            out.extend(executed)
            out.append(("template", "", index))
            index = end
        elif character == "/":
            if expression_can_start(out):
                end = read_regex(source, index)
                out.append(("regex", source[index:end], index))
                index = end
            else:
                out.append(("symbol", character, index))
                index += 1
        elif character.isalpha() or character in "_$":
            end = index + 1
            while end < len(source) and (source[end].isalnum() or source[end] in "_$"):
                end += 1
            out.append(("identifier", source[index:end], index))
            index = end
        elif character.isdigit() or (character == "-" and index + 1 < len(source) and source[index + 1].isdigit()):
            match = re.match(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", source[index:])
            if match is None:
                raise ParseFailure("unrecognized number")
            value = match.group(0)
            out.append(("number", value, index))
            index += len(value)
        elif stop_at_brace and character == "}" and brace_depth == 0:
            return out, index + 1
        elif character == "{":
            brace_depth += 1
            out.append(("symbol", character, index))
            index += 1
        elif character == "}":
            brace_depth -= 1
            if brace_depth < 0:
                raise ParseFailure("unbalanced closing brace")
            out.append(("symbol", character, index))
            index += 1
        elif source.startswith(("++", "--"), index):
            out.append(("symbol", source[index : index + 2], index))
            index += 2
        else:
            out.append(("symbol", character, index))
            index += 1
    if stop_at_brace:
        raise ParseFailure("unterminated template interpolation")
    return out, index


def tokens(source: str) -> list[Token]:
    """Tokenize enough JavaScript to isolate calls, literals and comments."""
    return token_segment(source)[0]


NON_LITERAL = object()


def skip_expression(items: list[Token], index: int) -> int:
    """Skip one non-literal property expression through its top-level delimiter."""
    start = index
    closing: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    while index < len(items):
        value = items[index][1]
        if not closing and value in (",", "}"):
            break
        if value in pairs:
            closing.append(pairs[value])
        elif value in (")", "]", "}") and (not closing or value != closing.pop()):
            raise ParseFailure("unbalanced non-literal property value")
        index += 1
    if index == start or closing:
        raise ParseFailure("unrecognized non-literal property value")
    return index


def parse_literal(items: list[Token], index: int) -> tuple[object, int]:
    """Parse JSON-like literal values accepted in an exec_command object."""
    if index >= len(items):
        raise ParseFailure("missing literal value")
    kind, value, _position = items[index]
    if kind == "string":
        return value, index + 1
    if kind == "number":
        return float(value) if any(marker in value for marker in ".eE") else int(value), index + 1
    if kind == "identifier" and value in ("true", "false", "null"):
        return {"true": True, "false": False, "null": None}[value], index + 1
    if value == "{":
        return parse_object(items, index)
    if value == "[":
        result: list[object] = []
        index += 1
        while index < len(items) and items[index][1] != "]":
            item, index = parse_literal(items, index)
            result.append(item)
            if index < len(items) and items[index][1] == ",":
                index += 1
            elif index >= len(items) or items[index][1] != "]":
                raise ParseFailure("unrecognized array literal")
        if index >= len(items):
            raise ParseFailure("unterminated array literal")
        return result, index + 1
    raise ParseFailure("value is not a literal")


def parse_object(items: list[Token], index: int) -> tuple[dict[str, object], int]:
    """Parse a literal object, rejecting computed or duplicate properties."""
    result: dict[str, object] = {}
    index += 1
    while index < len(items) and items[index][1] != "}":
        kind, key, _position = items[index]
        if kind not in ("identifier", "string"):
            raise ParseFailure("object property name is not literal")
        if key in result:
            raise ParseFailure(f"duplicate object property {key}")
        index += 1
        if index >= len(items) or items[index][1] != ":":
            raise ParseFailure(f"object property {key} lacks a colon")
        index += 1
        if key == "sandbox_permissions" and (index >= len(items) or items[index][0] != "string"):
            raise ParseFailure(f"{key} value is not a plain string literal")
        if key in ("cmd", "workdir") and (index >= len(items) or items[index][0] != "string"):
            result[key] = NON_LITERAL
            index = skip_expression(items, index)
        else:
            result[key], index = parse_literal(items, index)
        if index < len(items) and items[index][1] == ",":
            index += 1
        elif index >= len(items) or items[index][1] != "}":
            raise ParseFailure("unrecognized object literal")
    if index >= len(items):
        raise ParseFailure("unterminated object literal")
    return result, index + 1


def end_of_call(items: list[Token], open_index: int) -> int:
    """Find a call's closing parenthesis so later calls remain visible."""
    depth = 0
    for index in range(open_index, len(items)):
        if items[index][1] == "(":
            depth += 1
        elif items[index][1] == ")":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(items)


def source_escalations(source: str) -> tuple[list[Escalation], list[str]]:
    """Extract executed literal exec_command calls and all ambiguities."""
    if "sandbox_permissions" not in source and "require_escalated" not in source:
        return [], []
    try:
        items = tokens(source)
    except ParseFailure as error:
        return [], [str(error)]
    escalations: list[Escalation] = []
    problems: list[str] = []
    index = 0
    while index < len(items):
        kind, value, _position = items[index]
        if kind == "identifier" and value == "exec_command" and index + 1 < len(items) and items[index + 1][1] == "(":
            call_end = end_of_call(items, index + 1)
            argument = index + 2
            if argument >= len(items) or items[argument][1] != "{":
                problems.append("exec_command argument is not a literal object")
                index = call_end
                continue
            try:
                options, after = parse_object(items, argument)
                if after >= len(items) or items[after][1] != ")":
                    raise ParseFailure("exec_command has unrecognized arguments")
                sandbox = options.get("sandbox_permissions")
                if sandbox == "require_escalated":
                    command, workdir = options.get("cmd"), options.get("workdir")
                    if not isinstance(command, str):
                        raise ParseFailure("cmd value is not a plain string literal")
                    if not isinstance(workdir, str):
                        raise ParseFailure("workdir value is not a plain string literal")
                    escalations.append((command, workdir))
            except ParseFailure as error:
                problems.append(str(error))
            index = call_end
            continue
        if kind == "identifier" and value in ("require_escalated", "sandbox_permissions"):
            problems.append(f"{value} occurs outside an exec_command literal object")
        index += 1
    return escalations, problems


def function_escalations(raw: object) -> tuple[list[Escalation], list[str]]:
    """Read a function_call's JSON arguments structurally."""
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError as error:
        return [], [f"function_call arguments are not JSON ({error})"]
    if not isinstance(arguments, dict):
        return [], ["function_call arguments are not an object"]
    sandbox = arguments.get("sandbox_permissions")
    if sandbox is None:
        return [], []
    if not isinstance(sandbox, str):
        return [], ["sandbox_permissions value is not a plain string literal"]
    if sandbox != "require_escalated":
        return [], []
    command, workdir = arguments.get("cmd"), arguments.get("workdir")
    if not isinstance(command, str) or not isinstance(workdir, str):
        return [], ["escalated function_call lacks literal cmd or workdir"]
    return [(command, workdir)], []


CONNECTOR_EVENTS = ("mcp_tool_call_begin", "mcp_tool_call_end")
CONNECTOR_NAME = re.compile(r"(?<![\w$])mcp__[A-Za-z0-9_-]+")
TOOL_CALLS = ("custom_tool_call", "function_call")


def readable_string(value: object) -> str | None:
    """Keep a non-blank rollout field as recorded."""
    return value if isinstance(value, str) and value.strip() else None


@dataclass
class ConnectorCall:
    """The first line and the known metadata for one recorded call."""

    line: int
    server: str | None
    tool: str | None
    read_only_hint: bool | None
    call_id: str | None
    missing: set[str]

    def merge(self, other: ConnectorCall) -> None:
        """Fill gaps from another event and retain any malformed invocation evidence."""
        self.server = self.server or other.server
        self.tool = self.tool or other.tool
        if self.read_only_hint is None:
            self.read_only_hint = other.read_only_hint
        self.missing.update(other.missing)

    def display(self) -> str:
        """Render metadata on a single line without including arguments or results."""
        hint = "unknown" if self.read_only_hint is None else json.dumps(self.read_only_hint)
        missing = " missing=" + ",".join(sorted(self.missing)) if self.missing else ""
        return (
            f"CONNECTOR CALL at line {self.line}: server={json.dumps(self.server)} tool={json.dumps(self.tool)} "
            f"read_only_hint={hint} call_id={json.dumps(self.call_id)}{missing}"
        )


def connector_call(line: int, runtime: bool, payload: dict[str, object]) -> ConnectorCall | None:
    """Recognize a runtime event or a direct connector tool name."""
    missing: set[str] = set()
    if runtime:
        invocation = payload.get("invocation")
        fields = invocation if isinstance(invocation, dict) else {}
        server = readable_string(fields.get("server"))
        tool = readable_string(fields.get("tool"))
        if server is None:
            missing.add("invocation.server")
        if tool is None:
            missing.add("invocation.tool")
    else:
        name = payload.get("name")
        if not isinstance(name, str) or not name.startswith("mcp__"):
            return None
        first, separator, last = name.removeprefix("mcp__").partition("__")
        server = readable_string(first) if separator else None
        tool = readable_string(last if separator else first)
    hint = payload.get("read_only_hint")
    return ConnectorCall(
        line, server, tool, hint if isinstance(hint, bool) else None, readable_string(payload.get("call_id")), missing
    )


def report_connectors(
    observations: list[tuple[int, bool, dict[str, object]]], turn_id: object, started_line: int | None
) -> int:
    """Print attributed calls and mentions from the consumed prefix of the rollout."""
    calls: dict[str | int, ConnectorCall] = {}
    mentions: list[tuple[int, str]] = []
    selected_id = readable_string(turn_id)
    for line, runtime, payload in observations:
        if "turn_id" in payload:
            if selected_id is None or payload["turn_id"] != selected_id:
                continue
        elif (started_line is None and runtime) or (started_line is not None and line <= started_line):
            continue
        call = connector_call(line, runtime, payload)
        if call is not None:
            key = call.call_id if call.call_id is not None else line
            if key in calls:
                calls[key].merge(call)
            else:
                calls[key] = call
        if not runtime and payload.get("type") in TOOL_CALLS:
            identifiers = dict.fromkeys(
                name
                for field in ("input", "arguments")
                if isinstance(raw := payload.get(field), str)
                for name in CONNECTOR_NAME.findall(raw)
            )
            mentions.extend((line, f"CONNECTOR MENTION at line {line}: {name}") for name in identifiers)
    facts = [(call.line, call.display()) for call in calls.values()] + mentions
    for _, fact in sorted(facts, key=lambda item: item[0]):
        print(fact)
    return len(calls)


class ResultFileError(ValueError):
    """The selected file or the turn used to verify it is unavailable."""


TurnBoundary = tuple[object, object]
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LOG_CLOCK_TOLERANCE_NS = 1_000_000


def timestamp_ns(value: object, event: str) -> int:
    """Convert a timezone-aware rollout timestamp to nanoseconds exactly."""
    try:
        if isinstance(value, str):
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                microseconds = (timestamp - EPOCH) // timedelta(microseconds=1)
                return microseconds * 1_000
    except ValueError:
        pass
    raise ResultFileError(f"unreadable {event} timestamp")


def turn_window(started: TurnBoundary | None, completed: TurnBoundary | None) -> tuple[int, int]:
    """Require one matched start and completion in the selected turn."""
    if started is None:
        raise ResultFileError("missing task_started")
    if completed is None:
        raise ResultFileError("missing task_complete")
    start_id, start_time = started
    end_id, end_time = completed
    if not isinstance(start_id, str) or not start_id:
        raise ResultFileError("unreadable task_started turn_id")
    if not isinstance(end_id, str) or not end_id:
        raise ResultFileError("unreadable task_complete turn_id")
    if end_id != start_id:
        raise ResultFileError("task_complete turn_id does not match task_started")
    beginning = timestamp_ns(start_time, "task_started")
    end = timestamp_ns(end_time, "task_complete")
    if end < beginning:
        raise ResultFileError("task_complete timestamp precedes task_started")
    return beginning, end


def read_result_file(path: Path, beginning: int, end: int) -> bytes:
    """Check type and freshness and read the bytes through one descriptor."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ResultFileError("result file is absent") from None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ResultFileError("result file is a symbolic link") from None
        if error.errno == errno.ENXIO:
            raise ResultFileError("result file is not a regular file") from None
        raise ResultFileError(f"result file is unreadable ({error.strerror})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ResultFileError("result file is not a regular file")
        if info.st_mtime_ns < beginning - LOG_CLOCK_TOLERANCE_NS:
            raise ResultFileError("result file is older than the turn")
        if info.st_mtime_ns > end + LOG_CLOCK_TOLERANCE_NS:
            raise ResultFileError("result file was written after the turn")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read()
    except OSError as error:
        raise ResultFileError(f"result file is unreadable ({error.strerror})") from None
    finally:
        os.close(fd)


def clear_result(path: Path) -> None:
    """Remove only the prior audit artifact, including a dangling output link."""
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        raise ResultFileError(f"cannot remove earlier result.json ({error.strerror})") from None


esc_bad, reviewer, turn_error = [], None, None
last_assistant: str | None = None
last_final_answer: str | None = None
has_assistant_phase = False
started: TurnBoundary | None = None
completed: TurnBoundary | None = None
started_line: int | None = None
connector_observations: list[tuple[int, bool, dict[str, object]]] = []
log_problem = None
result_path = Path(out) / "result.json"
try:
    for index, e in enumerate(codexlog.iter_records(Path(log))):
        if index < start:
            continue
        if e.get("type") == "compacted":
            timestamp = e.get("timestamp", "")
            clock = timestamp[11:19] if isinstance(timestamp, str) else ""
            print(f"COMPACTION at line {index + 1} ({display_command(clock)})")
        payload = e.get("payload")
        p = payload if isinstance(payload, dict) else {}
        runtime_connector = e.get("type") == "event_msg" and p.get("type") in CONNECTOR_EVENTS
        name = p.get("name")
        if runtime_connector or (
            e.get("type") == "response_item"
            and (p.get("type") in TOOL_CALLS or (isinstance(name, str) and name.startswith("mcp__")))
        ):
            connector_observations.append((index + 1, runtime_connector, p))
        if e.get("type") == "turn_context":
            reviewer = p.get("approvals_reviewer")
        if p.get("type") in TOOL_CALLS:
            raw = p.get("arguments") or p.get("input") or ""
            if p.get("type") == "function_call":
                escalations, problems = function_escalations(raw)
            elif isinstance(raw, str):
                escalations, problems = source_escalations(raw)
            else:
                escalations, problems = [], ["custom_tool_call input is not source text"]
            for problem in problems:
                shown = f"needs inspection: {problem}"
                print(f"{e.get('timestamp', '')[11:19]} ESCALATION BAD [] {shown[:180]}")
                esc_bad.append(shown)
            for cmd, workdir in escalations:
                ok = escalation_allowed(cmd, workdir)
                shown = display_command(cmd)
                shown_workdir = display_command(workdir)
                print(
                    f"{e.get('timestamp', '')[11:19]} ESCALATION "
                    f"{'ok ' if ok else 'BAD'} [{shown_workdir}] {shown[:180]}"
                )
                if not ok:
                    esc_bad.append(cmd)
        if e.get("type") == "event_msg" and p.get("type") == "task_started":
            if started is not None:
                # Another turn started before the first finished.
                break
            started = p.get("turn_id"), e.get("timestamp")
            started_line = index + 1
        if p.get("type") == "task_complete" and (result_source is None or e.get("type") == "event_msg"):
            completed = p.get("turn_id"), e.get("timestamp")
            if started is not None and readable_string(started[0]) is not None and started[0] != completed[0]:
                continue
            if p.get("error") and (result_source is None or started is None or started[0] == completed[0]):
                err = p["error"]
                turn_error = (err.get("codex_error_info") or "error", err.get("message", ""))
            # One turn only: stop at its own completion, so that a later re-audit
            # never sweeps in the turns that followed.
            break
        if p.get("type") == "message" and p.get("role") == "assistant":
            c = p.get("content") or ""
            if isinstance(c, list):
                c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
            last_assistant = c
            if "phase" in p:
                has_assistant_phase = True
                if p["phase"] == "final_answer":
                    last_final_answer = c
except codexlog.LogError as error:
    log_problem = str(error)
except OSError as error:
    log_problem = f"{log}: cannot read ({error})"
except UnicodeError as error:
    log_problem = f"{log}: invalid UTF-8 ({error})"
turn_boundary = started or completed
connector_count = report_connectors(
    connector_observations, turn_boundary[0] if turn_boundary is not None else None, started_line
)
connector_status = 32 if connector_count else 0
if log_problem is not None:
    print(f"LOG ERROR: {log_problem}")
    try:
        clear_result(result_path)
    except ResultFileError as error:
        print(f"audit-turn: {error}", file=sys.stderr)
    sys.exit(8 | connector_status | (1 if esc_bad else 0))
print(f"connector calls: {connector_count}")
print("approvals_reviewer:", reviewer)
if turn_error:
    # A turn that ended on an error (usage limit, auth, ...) is an incident in
    # its own right, reported before the result check (exit 4).
    shown_kind = display_command(str(turn_error[0]))
    shown_message = display_command(str(turn_error[1])[:200])
    print(f"TURN ERROR: {shown_kind}: {shown_message}")
selected_reply = last_final_answer if result_source is not None and has_assistant_phase else last_assistant
final = "" if selected_reply is None else selected_reply
original_bytes = None
source_error = None
result_text = final
if result_source is not None:
    presence = "absent" if selected_reply is None else "present"
    print(f"final message: {presence} ({len(final.encode('utf-8'))} bytes)")
    try:
        original_bytes = read_result_file(result_source, *turn_window(started, completed))
        result_text = original_bytes.decode("utf-8")
    except ResultFileError as error:
        source_error = str(error)
    except UnicodeDecodeError:
        source_error = "result file is not UTF-8"
invalid: list[str] = []
can_write_result = True
try:
    clear_result(result_path)
except ResultFileError as error:
    invalid.append(str(error))
    can_write_result = False
with open(f"{out}/final-reply.md", "w", encoding="utf-8") as reply_file:
    reply_file.write(final)
schema: dict[str, object] | None = None
try:
    with open(schema_path, encoding="utf-8") as schema_file:
        candidate_schema = result_schema.parse_object(schema_file.read())
    result_schema.check_schema(candidate_schema)
    schema = candidate_schema
except result_schema.StrictJSONError as error:
    invalid.append(f"schema JSON does not parse: {error}")
except result_schema.SchemaError as error:
    invalid.append(f"schema error: {error}")
except Exception as error:
    invalid.append(f"schema check failed: {type(error).__name__}: {error}")
result: dict[str, object] | None = None
if source_error is not None:
    invalid.append(source_error)
else:
    try:
        result = result_schema.parse_object(result_text)
    except result_schema.StrictJSONError as error:
        invalid.append(f"JSON does not parse: {error}")
    except Exception as error:
        invalid.append(f"result parse failed: {type(error).__name__}: {error}")

copied_file = False
if result is not None and can_write_result:
    try:
        artifact = json.dumps(result, indent=2) if original_bytes is None else original_bytes
        codexlog.atomic_write(result_path, artifact)
        copied_file = original_bytes is not None
    except Exception as error:
        invalid.append(f"result check failed: {type(error).__name__}: {error}")
        try:
            clear_result(result_path)
        except ResultFileError as cleanup_error:
            invalid.append(str(cleanup_error))
        result = None
if result_source is not None:
    source = json.dumps(str(result_source))
    provenance = "unavailable"
    if copied_file and original_bytes is not None:
        provenance = f"{len(original_bytes)} bytes; sha256 {hashlib.sha256(original_bytes).hexdigest()}"
    print(f"result file: {source}; {provenance}")
if result is not None and schema is not None:
    try:
        invalid += result_schema.validate(result, schema)
    except Exception as error:
        invalid.append(f"result check failed: {type(error).__name__}: {error}")
print("result:", "valid" if not invalid else "INVALID: " + "; ".join(invalid))
sys.exit(connector_status | (1 if esc_bad else 0) | (2 if invalid else 0) | (4 if turn_error else 0))
