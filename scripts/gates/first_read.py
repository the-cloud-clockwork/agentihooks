import ast
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeGuard

from scripts.aicode_tokens import atomic_write
from scripts.gates.base import Call, Decision, Gate, Who

REASON = (
    "Run agentihooks seat brief before using other tools in this seated session. Run it alone, with no pipe, "
    "redirect or chained command; the profile binding canary also passes only alone, exactly as its instruction "
    "writes it."
)
PAGED = "Read pages with offset and limit count once they cover every line."
NUMBERED = re.compile(r"[ \t]*(\d+)→(.*)")
SED_PAGE = re.compile(r"([1-9]\d*),([1-9]\d*)p")
PROCESS_EXIT = re.compile(r"(?m)^Process exited with code (-?\d+)$")
TRANSPORT_HEADER = re.compile(
    r"(?:Chunk ID: \S+\n)?(?:Wall time: \d+(?:\.\d+)? seconds\n)?"
    r"Process exited with code -?\d+(?:\nOriginal token count: \d+)?"
)
CODEX_TOOL_OUTPUT_TOKENS = 10000
CODEX_BYTES_PER_TOKEN = 4
SESSION = re.compile(r"[A-Za-z0-9_-]+")
SESSION_KEYS = ("CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID")
CODEX_TRUNCATION = re.compile(r"\AWarning: truncated output \(original token count: \d+\)\nTotal output lines: \d+\n\n")
BRIEF_HEADER = re.compile(r"Seat \S+(?: of quick swarm quick-[0-9a-f]{8})?\.")
CONDITION = re.compile(
    r"(?:mcp__agentihooks(?:__|\.)|mcp_agentihooks_|)(?:condition_list|condition_show|condition_set|condition_clear)"
)
CANARY_EXIT = ast.dump(ast.parse("sys.exit(main(sys.argv[2]))").body[0])
EXIT_ECHO = re.compile(r"""; *echo (?: *(["'])[\w =:.-]*\$\?\1|[\w =:.-]*\$\?) *\Z""")
SHELL_META = "$`<>(){}|;&\n"
NAME_SAFE = "._-"
LITERAL = re.compile(r"""(?:[A-Za-z0-9_@%+=:,./-]| |'[^']*'|"'")*""")
EXEC_FIELD = r'\s*"?(?:cmd"?\s*:\s*"(?:[^"\\]|\\.)*"|(?:max_output_tokens|yield_time_ms)"?\s*:\s*\d+)\s*'
EXEC_CALL = rf"(?:await\s+)?tools\.exec_command\(\s*\{{{EXEC_FIELD}(?:,{EXEC_FIELD})*(?:,\s*)?\}}\s*\)"
EXEC_PROGRAM = re.compile(
    r"(?:[ \t]*// @exec:[^\r\n\u2028\u2029]*\r?\n)?"
    rf"\s*(?:(?:const\s+\w+\s*=\s*)?{EXEC_CALL}\s*(?:;\s*)?(?:text\(\w+\)\s*(?:;\s*)?)?"
    rf"|text\(\s*{EXEC_CALL}\s*\)\s*(?:;\s*)?)"
)


def _folder() -> Path:
    home = os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks"
    return Path(home) / "first-read"


def marker_path(session: str) -> Path:
    if not SESSION.fullmatch(session):
        raise ValueError("invalid first read session id")
    return _folder() / session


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


def is_quick_adopt(command: str) -> bool:
    """Whether ``command`` is the quick swarm adopt a seat runs, from inside its own pane, before its brief."""
    words = _words(command)
    return (
        len(words) == 7
        and Path(words[0]).name == "agentihooks"
        and words[1:3] == ["quick", "relaunch"]
        and words[4] == "--folder"
        and words[6] == "--adopt"
    )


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
    if text is None or not _sole_command(command, text):
        return False
    text = EXIT_ECHO.sub("", text)
    if not _literal(text):
        return False
    words = _words(text)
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
    from scripts.seat_brief import CHECKPOINT_HEADER, NO_SEAT, UNREACHABLE

    first = CODEX_TRUNCATION.sub("", response).partition("\n")[0]
    return BRIEF_HEADER.fullmatch(first) is not None or first in (NO_SEAT, CHECKPOINT_HEADER, UNREACHABLE)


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


def _result_parts(response: Any, shell_page: bool = False, page: str | None = None) -> list[Any]:
    if _record(response):
        return [
            response,
            *[
                part
                for key in ("content", "text", "toolUseResult")
                for part in _result_parts(response.get(key), shell_page, page)
            ],
            *[response[key] for key in ("stdout", "output") if isinstance(response.get(key), str)],
        ]
    if isinstance(response, list):
        items: list[Any] = response  # pyright: ignore[reportUnknownVariableType]
        return [part for item in items for part in _result_parts(item, shell_page, page)]
    if not isinstance(response, str):
        return []
    if response == page or _brief_output(response):
        return [response]
    envelope = _envelope(response)
    if envelope:
        return _enveloped_parts(response, envelope[1], shell_page)
    try:
        decoded = json.loads(response)
    except ValueError:
        return [response]
    return [response, *_result_parts(decoded, shell_page, page)]


def _enveloped_parts(response: str, body: str, shell_page: bool) -> list[Any]:
    status = _status(response)
    if shell_page and status is not None:
        parts = [body.strip()]
    else:
        try:
            decoded = json.loads(body)
        except ValueError:
            parts = (
                _result_parts(body.strip(), shell_page) if response.startswith("Script completed") else [body.strip()]
            )
        else:
            parts = _result_parts(decoded, shell_page)
    return [response, *([{"exit_code": status}] if status is not None else []), *parts]


def _envelope(text: str) -> tuple[str, str] | None:
    boundary = re.search(r"\n(?:Output|Final output):\n", text)
    if boundary is None:
        return None
    header, body = text[: boundary.start()], text[boundary.end() :]
    return (header, body) if header.startswith("Script completed") or TRANSPORT_HEADER.fullmatch(header) else None


def _status(text: str) -> int | None:
    envelope = _envelope(text)
    found = PROCESS_EXIT.search(envelope[0]) if envelope else None
    return int(found.group(1)) if found else None


def _lines(text: str) -> list[str]:
    """The lines of a brief as the Claude Read tool and sed count them: split on newlines alone, a carriage return
    before a newline dropped, and no line for the text after a final newline."""
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _delivered(text: str) -> list[list[str]]:
    envelope = _envelope(text)
    return [_lines(text), _lines(envelope[1])] if envelope else [_lines(text)]


def _incomplete(parts: list[Any]) -> bool:
    return any(
        bool(part.get("persistedOutputPath"))
        if _record(part)
        else part.startswith(("<persisted-output>", "Warning: truncated output"))
        for part in parts
    )


def _briefs() -> Path:
    return (_folder() / ".briefs").resolve()


def _brief_contents(side: Path) -> str | None:
    if side.parent.name != "tool-results" and side.parent != _briefs():
        return None
    try:
        return side.read_bytes().decode(errors="replace")
    except OSError:
        return None


def _codex_truncated(parts: list[Any]) -> bool:
    return any(isinstance(part, str) and CODEX_TRUNCATION.match(part) is not None for part in parts)


def save_brief(content: str, environ: Mapping[str, str]) -> None:
    session = next((environ[key] for key in SESSION_KEYS if environ.get(key)), "")
    if not SESSION.fullmatch(session):
        return
    side = _briefs_path(session)
    with contextlib.suppress(OSError):
        side.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(side, content.encode(), 0o600)


def _command_brief(session: str) -> Path | None:
    side, pending = _briefs_path(session).resolve(), _pending_path(session)
    content = _brief_contents(side)
    if content is None or not _brief_output(content):
        return None
    if pending.exists() and side.stat().st_mtime_ns <= pending.stat().st_mtime_ns:
        return None
    return side


def _written_brief(session: str) -> Path | None:
    from scripts import seat_brief

    saved = _command_brief(session)
    if saved is not None:
        return saved
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
        code = seat_brief.main(["brief"])
    content = output.getvalue()
    if code != 0 or not _brief_output(content):
        return None
    side = _briefs_path(session)
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text(content)
    return side.resolve()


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


def _ranges_path(session: str) -> Path:
    return marker_path(session).parent / ".ranges" / session


def _briefs_path(session: str) -> Path:
    return marker_path(session).parent / ".briefs" / session


def _pending(session: str) -> Path | None:
    try:
        return Path(_pending_path(session).read_text())
    except FileNotFoundError:
        return None


def _saved_read(call: Call) -> bool:
    args: dict[str, Any] = call.tool_input  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return pending_read(call.session, str(args.get("file_path") or args.get("path")))


def pending_read(session: str, path: str) -> bool:
    """Whether the path is the saved brief this session still has to read."""
    pending = _pending(session)
    return pending is not None and Path(path).resolve() == pending


def _forget(session: str) -> None:
    for path in (_pending_path(session), _ranges_path(session), _briefs_path(session)):
        path.unlink(missing_ok=True)


def _complete(session: str) -> None:
    path = marker_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1")
    _forget(session)


def _file_page(part: dict[str, Any], side: Path, content: str) -> tuple[int, int] | None:
    """The line range of the saved brief a structured Read result delivers, counted as the Claude Read tool counts:
    split on newlines, so a final newline opens one more, empty line that a page may carry."""
    file = part.get("file")
    if not _record(file):
        return None
    if file.get("filePath") is not None and Path(str(file["filePath"])).resolve() != side:
        return None
    if not all(type(file.get(key)) is int for key in ("startLine", "numLines", "totalLines")):
        return None
    first, count, text = file["startLine"], file["numLines"], file.get("content")
    if count < 1 or not isinstance(text, str):
        return None
    lines = _lines(content)
    closed = content.endswith("\n") and file["totalLines"] == len(lines) + 1
    counted, delivered = ([*lines, ""], text.replace("\r\n", "\n").split("\n")) if closed else (lines, _lines(text))
    page = counted[first - 1 : first - 1 + count]
    if file["totalLines"] != len(counted) or len(page) != count or delivered != page:
        return None
    return first, first + count - 1


def _numbered_page(text: str, lines: list[str]) -> tuple[int, int] | None:
    delivered = [match.groups() for line in _lines(text) if (match := NUMBERED.fullmatch(line)) is not None]
    if not delivered:
        return None
    first = int(delivered[0][0])
    expected = [
        (str(number), lines[number - 1]) for number in range(first, first + len(delivered)) if number <= len(lines)
    ]
    return (first, first + len(delivered) - 1) if delivered == expected else None


def _failed(parts: list[Any]) -> bool:
    return _incomplete(parts) or any(
        _record(part)
        and (
            any(part.get(flag) for flag in ("isError", "is_error", "interrupted", "session_id"))
            or ("exit_code" in part and (type(part["exit_code"]) is not int or part["exit_code"] != 0))
        )
        for part in parts
    )


def _pending_brief(session: str) -> tuple[Path, str] | None:
    side = _pending(session)
    content = _brief_contents(side) if side is not None else None
    if side is None or content is None or not _brief_output(content):
        return None
    return side, content


def _agrees(args: dict[str, Any], page: tuple[int, int]) -> bool:
    offset, limit = args.get("offset", 1), args.get("limit")
    if type(offset) is not int or (limit is not None and type(limit) is not int):
        return False
    return max(offset, 1) == page[0] and (limit is None or limit > page[1] - page[0])


def _merged(ranges: list[tuple[int, int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return merged


def _record_page(session: str, side: Path, content: str, page: tuple[int, int]) -> None:
    from scripts.platform_compat import file_lock

    path = _ranges_path(session)
    brief = [str(side), hashlib.sha256(content.encode()).hexdigest()]
    with file_lock(path.parent / ".lock"):
        try:
            record: dict[str, Any] = json.loads(path.read_text())
        except (OSError, ValueError):
            record = {}
        kept: list[list[int]] = record["ranges"] if record.get("brief") == brief else []
        ranges = _merged([*((first, last) for first, last in kept), page])
        if ranges[0][0] == 1 and ranges[0][1] >= len(_lines(content)):
            _complete(session)
            return
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"brief": brief, "ranges": ranges}))


def _mark_read(call: Call, parts: list[Any]) -> None:
    brief = _pending_brief(call.session) if _saved_read(call) and not _failed(parts) else None
    if brief is None:
        return
    side, content = brief
    lines = _lines(content)
    for part in parts:
        page = _file_page(part, side, content) if _record(part) else _numbered_page(part, lines)
        if page is not None and _agrees(call.tool_input, page):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            _record_page(call.session, side, content, page)
            return


def _shell_page(call: Call) -> tuple[int, int | None] | None:
    text = _command(call.command)
    if text is None or not _literal(text) or not _sole_command(call.command, text):
        return None
    words = _words(call.command)
    side = _pending(call.session)
    if side is None or side.parent != _briefs() or not words or words[-1] != str(side):
        return None
    if words[:-1] == ["cat"]:
        return 1, None
    match = SED_PAGE.fullmatch(words[2]) if len(words) == 4 and words[:2] == ["sed", "-n"] else None
    return (int(match.group(1)), int(match.group(2))) if match else None


def _mark_shell(session: str, page: tuple[int, int | None], parts: list[Any]) -> None:
    brief = _pending_brief(session)
    if brief is None or _failed(parts):
        return
    side, content = brief
    lines = _lines(content)
    first, last = page[0], len(lines) if page[1] is None else min(page[1], len(lines))
    expected = lines[first - 1 : last]
    if expected and any(isinstance(part, str) and expected in _delivered(part) for part in parts):
        _record_page(session, side, content, (first, last))


def _expected_page(session: str, page: tuple[int, int | None] | None) -> str | None:
    if page is None:
        return None
    brief = _pending_brief(session)
    *lines, tail = ("" if brief is None else brief[1]).split("\n")
    return None if brief is None else "".join([*(line + "\n" for line in lines), tail][page[0] - 1 : page[1]])


def mark(payload: dict[str, Any]) -> None:
    if payload.get("tool_name") not in {"Bash", "Read"}:
        return
    call = Call.from_payload(payload)
    if not call.session or not _member():
        return
    response = payload.get("tool_response")
    page = _shell_page(call) if call.tool == "Bash" else None
    expected = _expected_page(call.session, page)
    parts = [
        *_result_parts(response, page is not None, expected),
        *_result_parts(payload.get("toolUseResult"), page is not None, expected),
    ]
    if call.tool == "Read":
        _mark_read(call, parts)
        return
    if page is not None:
        _mark_shell(call.session, page, parts)
        return
    if not is_brief(call.command) or not _succeeded(response):
        return
    if _incomplete(parts):
        side = _saved_brief(parts)
        if side is None and _codex_truncated(parts):
            side = _written_brief(call.session)
        if side is not None:
            pending = _pending_path(call.session)
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(str(side))
        return
    _complete(call.session)


def reset(payload: dict[str, Any]) -> None:
    session = str(payload.get("session_id") or "")
    if not session:
        return
    if payload.get("source") == "compact":
        marker_path(session).unlink(missing_ok=True)
        _forget(session)
    path = membership_path(session)
    if _member():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1")
    else:
        path.unlink(missing_ok=True)


def _codex_output_tokens() -> int:
    import tomllib

    from scripts.targets.codex_target import codex_home

    try:
        value = tomllib.loads((codex_home() / "config.toml").read_text()).get("tool_output_token_limit")
    except (OSError, tomllib.TOMLDecodeError):
        return CODEX_TOOL_OUTPUT_TOKENS
    return value if type(value) is int and value > 0 else CODEX_TOOL_OUTPUT_TOKENS


def page_lines(content: str) -> int:
    """Lines per sed page of a gate saved brief: three quarters of the Codex tool output budget, its token limit at
    four bytes per token, over the brief's longest line; a single line longer than that budget cannot fit. The brief
    must hold at least one line."""
    longest = max(len(line.encode()) + 1 for line in _lines(content))
    return max(1, _codex_output_tokens() * CODEX_BYTES_PER_TOKEN * 3 // 4 // longest)


def _refusal(pending: Path | None) -> str:
    if pending is None:
        return REASON
    lead = f"Read the full saved seat brief at {pending} before using other tools."
    if pending.parent != _briefs():
        return f"{lead} {PAGED}"
    content = _brief_contents(pending)
    lines = page_lines(content) if content else 0
    size = f" in pages of at most {lines} line{'s' * (lines != 1)}, which fit the Codex output cap" if lines else ""
    return (
        f"{lead} Print it with sed -n 'FIRST,LASTp' {pending}{size}; pages count once they cover every line, "
        "and a page cut by the Codex output cap does not."
    )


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
        if call.tool == "Bash" and (
            is_brief(call.command) or is_quick_adopt(call.command) or _canary(call.command) or _shell_page(call)
        ):
            return Decision()
        if call.tool == "Read" and (_opening(call, who) or _saved_read(call)):
            return Decision()
        if marker_path(call.session).is_file():
            return Decision()
        return Decision(allowed=False, reason=_refusal(_pending(call.session)))
