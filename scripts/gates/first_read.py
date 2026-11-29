import ast
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any, TypeGuard

from scripts.gates.base import Call, Decision, Gate, Who

REASON = "Run agentihooks seat brief before using other tools in this seated session."
SESSION = re.compile(r"[A-Za-z0-9_-]+")
CODEX_TRUNCATION = re.compile(r"\AWarning: truncated output \(original token count: \d+\)\nTotal output lines: \d+\n\n")
BRIEF_HEADER = re.compile(r"Seat \S+(?: of quick swarm quick-[0-9a-f]{8})?\.")
CONDITION = re.compile(
    r"(?:mcp__agentihooks(?:__|\.)|mcp_agentihooks_|)(?:condition_list|condition_show|condition_set|condition_clear)"
)
CANARY_EXIT = ast.dump(ast.parse("sys.exit(main(sys.argv[2]))").body[0])
SHELL_META = "$`<>(){}|;&\n"
NAME_SAFE = "._-"
LITERAL = re.compile(r"""(?:[A-Za-z0-9_@%+=:,./-]| |'[^']*'|"'")*""")
EXEC_FIELD = r'\s*"?(?:cmd"?\s*:\s*"(?:[^"\\]|\\.)*"|(?:max_output_tokens|yield_time_ms)"?\s*:\s*\d+)\s*'
EXEC_CALL = rf"(?:await\s+)?tools\.exec_command\(\s*\{{{EXEC_FIELD}(?:,{EXEC_FIELD})*,?\s*\}}\s*\)"
EXEC_PROGRAM = re.compile(
    r"(?:[ \t]*// @exec:[^\r\n\u2028\u2029]*\r?\n)?"
    rf"\s*(?:(?:const\s+\w+\s*=\s*)?{EXEC_CALL}\s*;?(?:\s*text\(\w+\)\s*;?)?|text\(\s*{EXEC_CALL}\s*\)\s*;?)\s*"
)


def marker_path(session: str) -> Path:
    if not SESSION.fullmatch(session):
        raise ValueError("invalid first read session id")
    home = os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks"
    return Path(home) / "first-read" / session


def membership_path(session: str) -> Path:
    return marker_path(session).parent / ".members" / session


def _member(who: Who | None = None) -> bool:
    if os.environ.get("AGENTIHOOKS_QUICK_SEAT"):
        return True
    identity: Who = who or Who.from_env()  # pyright: ignore[reportUnknownMemberType]
    return identity.pinned


def _command(command: str) -> str | None:
    from hooks.targets.normalizer import exec_calls

    calls = exec_calls(command)
    if not calls:
        return command
    if len(calls) != 1 or len(re.findall(r"\btools\b", command)) != 1:
        return None
    return calls[0].get("cmd")


def _words(command: str) -> list[str]:
    text = _command(command)
    if text is None:
        return []
    try:
        words = shlex.split(text)
        return [] if words and any(char in words[0] for char in SHELL_META) else words
    except ValueError:
        return []


def is_brief(command: str) -> bool:
    words = _words(command)
    return len(words) == 3 and Path(words[0]).name == "agentihooks" and words[1:] == ["seat", "brief"]


def _canary_statement(statement: ast.stmt) -> bool:
    if ast.dump(statement) == CANARY_EXIT:
        return True
    if isinstance(statement, ast.Import):
        return [(alias.name, alias.asname) for alias in statement.names] == [("sys", None)]
    if isinstance(statement, ast.ImportFrom):
        return statement.module == "scripts.profiles.binding" and [
            (alias.name, alias.asname) for alias in statement.names
        ] == [("main", None)]
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return False
    call = statement.value
    return (
        ast.unparse(call.func) == "sys.path.insert"
        and not call.keywords
        and len(call.args) == 2
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value == 0
        and isinstance(call.args[1], ast.Constant)
        and isinstance(call.args[1].value, str)
    )


def _literal(text: str) -> bool:
    return LITERAL.fullmatch(text) is not None


def _sole_command(command: str, text: str) -> bool:
    return text == command or EXEC_PROGRAM.fullmatch(command) is not None


def _canary(command: str) -> bool:
    text = _command(command)
    if text is None or not _literal(text) or not _sole_command(command, text):
        return False
    words = _words(command)
    if len(words) != 5 or not re.fullmatch(r"python[0-9.]*", Path(words[0]).name):
        return False
    if words[1] != "-c" or words[3] != "--canary" or not re.fullmatch(r"[0-9a-fA-F]+", words[4]):
        return False
    try:
        statements = ast.parse(words[2]).body
    except SyntaxError:
        return False
    return any(ast.dump(statement) == CANARY_EXIT for statement in statements) and all(
        _canary_statement(statement) for statement in statements
    )


def _opening(call: Call, who: Who) -> bool:
    from scripts.herdr_panes import run_folder

    args: dict[str, Any] = call.tool_input  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    path = Path(str(args.get("file_path") or args.get("path")))
    if path.parent.resolve() != run_folder(dict(os.environ)).resolve():
        return False
    names = {who.name, who.name.replace("@", "-"), os.environ.get("AGENTIHOOKS_QUICK_SEAT")}
    prefixes = {
        "".join(char if char.isalnum() or char in NAME_SAFE else "_" for char in name) for name in names if name
    }
    return any(
        re.fullmatch(re.escape(prefix) + r"-\d{6}-\d{6}-\d+\.(?:prompt|opening)", path.name) for prefix in prefixes
    )


def _brief_output(response: str) -> bool:
    from scripts.seat_brief import NO_SEAT

    first = CODEX_TRUNCATION.sub("", response).partition("\n")[0]
    return BRIEF_HEADER.fullmatch(first) is not None or first == NO_SEAT


def _text_succeeded(response: str) -> bool:
    try:
        decoded: object = json.loads(response)
    except ValueError:
        if response.startswith("Script completed") and "\nOutput:\n" in response:
            return _succeeded(response.partition("\nOutput:\n")[2].strip())
        if _brief_output(response):
            return True
        header = response.partition("\nFinal output:")[0]
        status = re.search(r"^Process exited with code (-?\d+)$", header, re.MULTILINE)
        return status is not None and status.group(1) == "0"
    return _succeeded(decoded)


def _succeeded(response: object) -> bool:
    if isinstance(response, str):
        return _text_succeeded(response)
    if not isinstance(response, dict):
        return False
    result: dict[str, Any] = response  # pyright: ignore[reportUnknownVariableType]
    if result.get("isError") or result.get("is_error") or result.get("interrupted") or result.get("session_id"):
        return False
    if "exit_code" in result:
        return type(result["exit_code"]) is int and result["exit_code"] == 0
    if result.get("type") == "text":
        return _succeeded(result.get("text"))
    content = result.get("content")
    if isinstance(content, list):
        blocks: list[object] = content  # pyright: ignore[reportUnknownVariableType]
        return bool(blocks) and all(_succeeded(block) for block in blocks)
    return "stdout" in result and result.get("interrupted") is False


def _record(value: Any) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def _result_parts(response: Any) -> list[Any]:
    if _record(response):
        return [
            response,
            *[
                part
                for key in ("content", "text", "stdout", "output", "toolUseResult")
                for part in _result_parts(response.get(key))
            ],
        ]
    if isinstance(response, list):
        items: list[Any] = response  # pyright: ignore[reportUnknownVariableType]
        return [part for item in items for part in _result_parts(item)]
    if not isinstance(response, str):
        return []
    try:
        decoded = json.loads(response)
    except ValueError:
        if response.startswith("Script completed") and "\nOutput:\n" in response:
            return [response, *_result_parts(response.partition("\nOutput:\n")[2].strip())]
        return [response]
    return [response, *_result_parts(decoded)]


def _incomplete(parts: list[Any]) -> bool:
    return any(
        bool(part.get("persistedOutputPath"))
        if _record(part)
        else "<persisted-output>" in part or re.search(r"(?m)^Warning: truncated output", part) is not None
        for part in parts
    )


def _brief_contents(side: Path) -> str | None:
    from hooks.observability.agent_trace import _persisted_result  # pyright: ignore[reportPrivateUsage, reportUnknownVariableType]

    result: dict[str, Any] = _persisted_result({"toolUseResult": {"persistedOutputPath": str(side)}}, {})[0]  # pyright: ignore[reportUnknownVariableType]
    content = result.get("content")
    return content if isinstance(content, str) else None


def _saved_brief(parts: list[Any]) -> Path | None:
    for part in parts:
        if _record(part):
            value = part.get("persistedOutputPath")
        else:
            match = re.search(r"Full output saved to: ([^\r\n<]+)", part)
            value = match.group(1) if match else None
        if not isinstance(value, str):
            continue
        side = Path(value).resolve()
        content = _brief_contents(side)
        if content is not None and _brief_output(content) and not _incomplete(_result_parts(content)):
            return side
    return None


def _pending_path(session: str) -> Path:
    return marker_path(session).parent / ".pending" / session


def _pending(session: str) -> Path | None:
    try:
        return Path(_pending_path(session).read_text())
    except FileNotFoundError:
        return None


def _saved_read(call: Call) -> bool:
    pending = _pending(call.session)
    args: dict[str, Any] = call.tool_input  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return pending is not None and Path(str(args.get("file_path") or args.get("path"))).resolve() == pending


def mark(payload: dict[str, Any]) -> None:
    if payload.get("tool_name") != "Bash":
        return
    call = Call.from_payload(payload)
    response = payload.get("tool_response")
    if not call.session or not is_brief(call.command) or not _succeeded(response) or not _member():
        return
    parts = [*_result_parts(response), *_result_parts(payload.get("toolUseResult"))]
    if _incomplete(parts):
        side = _saved_brief(parts)
        if side is not None:
            pending = _pending_path(call.session)
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(str(side))
        return
    path = marker_path(call.session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1")
    _pending_path(call.session).unlink(missing_ok=True)


def reset(payload: dict[str, Any]) -> None:
    session = str(payload.get("session_id") or "")
    if not session:
        return
    if payload.get("source") == "compact":
        marker_path(session).unlink(missing_ok=True)
        _pending_path(session).unlink(missing_ok=True)
    path = membership_path(session)
    if _member():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1")
    else:
        path.unlink(missing_ok=True)


class FirstRead(Gate):
    name = "first-read"
    default_mode = "enforce"

    def matches(self, call: Call) -> bool:
        if not _member() or not call.session:
            return False
        try:
            return not marker_path(call.session).is_file()
        except (OSError, ValueError):
            return True

    def decide(self, call: Call, who: Who, state: object) -> Decision:
        if not _member(who) or not call.session:
            return Decision()
        if call.tool == "ToolSearch" or CONDITION.fullmatch(call.tool):
            return Decision()
        if call.tool == "Bash" and (is_brief(call.command) or _canary(call.command)):
            return Decision()
        if call.tool == "Read" and (_opening(call, who) or _saved_read(call)):
            return Decision()
        if marker_path(call.session).is_file():
            return Decision()
        pending = _pending(call.session)
        reason = f"Read the full saved seat brief at {pending} before using other tools." if pending else REASON
        return Decision(allowed=False, reason=reason)
