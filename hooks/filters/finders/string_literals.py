import html
import io
import re
import tokenize
from pathlib import PurePath

_WEB_SUFFIXES = {".js", ".ts", ".jsx", ".tsx", ".vue", ".svelte", ".html", ".htm"}
_WEB = re.compile(r"""(?P<quote>["'`])(?P<literal>(?:\\.|(?!(?P=quote)).)*)(?P=quote)|>(?P<node>[^<>]+)<""", re.DOTALL)
_DELIMITER = re.compile(r"(?i)^[rubf]*(\"\"\"|'''|\"|')")
_SPACE = re.compile(r"\s")
_CODE = re.compile(r"[\w.$!?:+*/%=<>&|,()-]+", re.ASCII)
_INDEX = re.compile(r"""\['[^'"\]]*'\]|\["[^'"\]]*"\]|\[[\w.:-]*\]""", re.ASCII)
_GAP = re.compile(r"\s+", re.ASCII)
_WORD = re.compile(r"\w", re.ASCII)
_HEX = "[0-9a-fA-F]"
_ESCAPE = re.compile(
    rf"\\(?:[nrt]|N\{{[^{{}}]+\}}|u\{{0*((?:10|{_HEX})?{_HEX}{{1,4}})\}}|U00((?:10|0{_HEX}){_HEX}{{4}})"
    rf"|u({_HEX}{{4}})|x({_HEX}{{2}}))"
)


def _finding(text: str, start: int, end: int) -> dict:
    return {"start": start, "end": end, "text": text[start:end], "reason": "user-facing literal"}


def _python(text: str) -> list[dict]:
    offsets = [0]
    for line in text.split("\n")[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    findings = []
    stack: list[int] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for token in tokens:
            kind = tokenize.tok_name[token.type]
            if token.type != tokenize.STRING and kind not in {"FSTRING_START", "FSTRING_END"}:
                continue
            start = offsets[token.start[0] - 1] + token.start[1]
            end = offsets[token.end[0] - 1] + token.end[1]
            if kind == "FSTRING_START":
                stack.append(start + len(token.string))
            elif kind == "FSTRING_END":
                literal_start = stack.pop()
                if not stack:
                    findings.append(_finding(text, literal_start, start))
            elif token.type == tokenize.STRING and not stack:
                delimiter = _DELIMITER.match(token.string)
                findings.append(_finding(text, start + delimiter.end(), end - len(delimiter[1])))
    except (tokenize.TokenError, IndentationError):
        pass
    return [item for item in findings if _holds_word(item["text"])]


def _unescape(match: re.Match[str]) -> str:
    return chr(int(match[match.lastindex], 16)) if match.lastindex else " "


def _run_end(text: str, at: int, brace: str) -> int:
    while text.startswith(brace, at):
        at += 1
    return at


def _expression_end(text: str, at: int) -> int:
    while True:
        if part := _CODE.match(text, at) or _INDEX.match(text, at):
            at = part.end()
        elif (gap := _GAP.match(text, at)) and not (_WORD.match(text, at - 1) and _WORD.match(text, gap.end())):
            at = gap.end()
        else:
            return at


def _without_placeholders(text: str) -> str:
    shown: list[str] = []
    kept = 0
    start = text.find("{")
    while start >= 0:
        opened = _run_end(text, start, "{")
        end = _expression_end(text, opened)
        closed = _run_end(text, end, "}")
        if closed > end:
            shown += [text[kept:start], " "]
            kept = opened = closed
        start = text.find("{", opened)
    return "".join([*shown, text[kept:]])


def _holds_word(text: str) -> bool:
    shown = _without_placeholders(_ESCAPE.sub(_unescape, text))
    return any(character.isalpha() for character in html.unescape(shown))


def find(text: str, path: str, tool: str) -> list[dict]:
    suffix = PurePath(path).suffix.lower()
    if suffix == ".py":
        return _python(text)
    if suffix in _WEB_SUFFIXES:
        findings = []
        for match in _WEB.finditer(text):
            group = "literal" if match["quote"] else "node"
            if _holds_word(match[group]) and (group == "node" or _SPACE.search(match[group])):
                findings.append(_finding(text, match.start(group), match.end(group)))
        return findings
    return []
