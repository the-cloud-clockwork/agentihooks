"""The master hotfix window: the operator's typed allow-master-coding, anywhere in his prompt and in any case, lets the master seat
code until he types deny-master-coding or disallow-master-coding, or the session restarts.

Only a prompt the operator typed in the master pane opens or closes it; agent text, tool output and relays never do.
"""

import json
import os
import re
import time
from collections.abc import Mapping
from glob import glob
from pathlib import Path
from typing import Any

from hooks.context import github_endpoint
from hooks.context.hidden_commands import Located, revealed
from hooks.context.shell_commands import _endpoint

OPEN = re.compile(r"(?<![\w-])allow-master-coding(?![\w-])", re.IGNORECASE)
CLOSE = re.compile(r"(?<![\w-])(?:deny|disallow)-master-coding(?![\w-])", re.IGNORECASE)
PERMISSION_TOOLS = ("AskUserQuestion", "ExitPlanMode")
MASTER_TASK = re.compile(r"master(?:-\d+)?")
PROTECTION = re.compile(r"\bgh\s+(?:ruleset\b|api\b[^\n;&|]*(?:/rulesets\b|/branches/[^\s/]+/protection\b))")
PROTECTION_MUTATION = re.compile(
    r"(?:create|update|delete)(?:RepositoryRuleset|BranchProtectionRule)\b|deleteRepository\b"
)
PROTECTION_PATH = re.compile(
    r"/+(?:(?:repos/[^/]+|repositories|orgs|organizations|enterprises)/[^/]+/)?"
    r"(?:rulesets|branches/.+/protection)(?:/|$)"
)
REPOSITORY_PATH = re.compile(r"/+(?:repos/[^/]+/[^/]+|repositories/[^/]+)/?")
READS = github_endpoint.READS
SETTINGS_HINT = re.compile(r"(?<![\w-])-(?:\w*K|-(?:expand-)?conf)")
SETTINGS_WORD = re.compile(r"-\w*K|--(?:expand-)?config")
DELETE_OR_UNKNOWN = re.compile(r"DELETE$|\$")
API_HOST = "api.github.com"
API_ROOT = f"https://{API_HOST}"
GITHUB_ADDRESS = re.compile(
    r"(?:--url=)?(?:https?://)?(?:[^/@]*@)?(?:api\.github\.com(?::\d+)?|\$\{?\w+\}?)(/[^?#]*).*", re.IGNORECASE
)
ASSIGNED = re.compile(r"(?:^|[\s;&|(])([A-Za-z_]\w*)=[\"']?([^\s\"';&|]+)")
VARIABLE = re.compile(r"\$\{?([A-Za-z_]\w*)\}?")
METHOD = re.compile(r"(?:--(?:request|method)(?=$|=)|-[nsSkLfiIvgGNaj#0-9]*X)=?(.*)")
BODY = re.compile(r"--(?:data(?:-[a-z]+)?|input|json|form(?:-string)?|upload-file)(?:$|=)|-[nsSkLfiIvgNaj#0-9]*[dFT]")
AS_QUERY = re.compile(r"--get$|-[nsSkLfiIvgNaj#0-9]*G")
GRAPHQL = re.compile(r"(?:^|/)graphql(?:[?#]|$)")
QUERY_FIELD = re.compile(r"^(?:--(?:raw-)?field=|-[fF])?query=")
FIELD_OPTION = re.compile(r"--(?:raw-)?field|-[fF]")
VARIABLE_FIELD = re.compile(r"(--(?:raw-)?field=|-[fF])?(?!query=)[^=\s]+=")
TEXT_VALUE = re.compile(r'"""(?:\\"""|(?!""").)*+"""|"(?:\\.|[^"\\\r\n])*+"|#[^\r\n]*', re.DOTALL)
DOCUMENT = re.compile(
    r"\s*(?:\{|(?:query|mutation|subscription|fragment)\b)(?:[(\[:,]\s*+(?:\$\w+)?+|\$\w+\s*:|[^\"\\`$(\[:,])*+"
)
BODY_WITH_QUERY = re.compile(r'\s*\{.*"query"\s*:\s*"', re.DOTALL)
UNICODE_ESCAPE = re.compile(r"(?<!\\)\\++u([0-9a-fA-F]{4})")
WHITESPACE_ESCAPE = re.compile(r"(?<!\\)\\++[nrt]")
QUOTING = re.compile(r"[\\'\"]")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)^\t*\2$", re.DOTALL | re.MULTILINE)
FILE_MARKS = re.compile(r"[=@<]")
SHELL_BREAKS = re.compile(r"[\s'\"`();|&]+")
NOTICES = {
    "open": "Master hotfix window open until deny-master-coding or a session restart: the master may create a worktree with wt.sh new, edit "
    "inside it, commit, push its branch and, in agentihooks and agentihooks-bundle, push it straight to dev on green, "
    "no pull request. Main, rulesets, branch protection, credential files and secrets stay closed. deny-master-coding ends it.",
    "closed": "Master hotfix window closed: the master no longer edits code.",
}
CREDENTIALS = re.compile(
    r"(?:^|/)(?:\.env(?:\.[\w.-]+)?|[\w.-]+\.env|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.pgpass)$"
)
TEMPLATES = (".example", ".sample", ".template", ".dist")
PROTECTION_REFUSAL = (
    "BLOCKED: the master never changes rulesets or branch protection and never deletes a repository, "
    "inside the hotfix window or out of it. A change on GitHub whose endpoint or number cannot be read in the command "
    "counts as one: write the whole address out in plain text."
)
SETTINGS_REFUSAL = (
    "BLOCKED: this curl call takes settings from a file, and with them it may change a ruleset, a branch protection or "
    "a repository on GitHub. Write the method and the whole address in the command and keep a login in a file with "
    "-H @file, or name a settings file that is there before the command runs, that nothing else in the command names "
    "and that holds a plain read."
)


def seat_path(session_id: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "master_seats" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".json")


def seat(session_id: str | None) -> dict[str, object]:
    if not session_id:
        return {}
    try:
        data = json.loads(seat_path(session_id).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def record_seat(session_id: str, slug: str, name: str) -> None:
    target = seat_path(session_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"slug": slug, "name": name}))


def bound(session_id: str | None, environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    """The swarm and the name this session works under: its launch variables, else the master seat it took by hand."""
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM", ""), env.get("AGENTIHOOKS_AGENT_NAME", "")
    if slug and name:
        return slug, name
    taken = seat(session_id)
    return str(taken.get("slug") or ""), str(taken.get("name") or "")


def is_master(session_id: str | None = None) -> bool:
    if os.environ.get("AGENTIHOOKS_SWARM") and MASTER_TASK.fullmatch(str(os.environ.get("AGENTIHOOKS_SWARM_TASK"))):
        return True
    return bool(session_id) and seat_path(session_id).is_file()


def path(session_id: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "master_coding" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".json")


def observe(session_id: str | None, prompt: str | None, typed: bool, now: float | None = None) -> str:
    """Open or close the window on the operator's typed phrase in the master pane; returns open, closed or ''.
    The opening phrase does not count inside a paste."""
    from scripts.swarm.order_limits import typed_only

    if not (session_id and typed and is_master(session_id)):
        return ""
    if CLOSE.search(str(prompt)):
        close(session_id)
        return "closed"
    if not OPEN.search(typed_only(str(prompt))):
        return ""
    path(session_id).parent.mkdir(parents=True, exist_ok=True)
    path(session_id).write_text(json.dumps({"at": time.time() if now is None else now}))
    return "open"


def close(session_id: str | None) -> None:
    if session_id:
        path(session_id).unlink(missing_ok=True)


def opened_for_blockers(session_id: str) -> bool:
    try:
        data = json.loads(path(session_id).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("reason") == "blockers")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]


def is_open(session_id: str) -> bool:
    return bool(session_id) and is_master(session_id) and path(session_id).is_file()


def closed_in_window(value: str, cwd: Path) -> bool:
    """Credential files stay closed even while the window is open."""
    target = (cwd / Path(value).expanduser()).resolve()
    return bool(CREDENTIALS.search(str(target))) and not str(target).endswith(TEMPLATES)


def asks_operator(tool_name: str, session_id: str | None) -> bool:
    """Whether a permission prompt for this tool may reach the operator: always unbound, bound only after operator on."""
    from hooks.context.operator_mode import _heard

    return tool_name in PERMISSION_TOOLS and _heard(session_id)


def _expanded(name: str) -> str:
    return os.path.expandvars(os.path.expanduser(name))


def _text(source: Path) -> str:
    """The text of a regular file, or nothing for a word that names none: a shell guard that raises lets the call run."""
    try:
        return source.read_bytes().decode("latin-1") if source.is_file() else ""
    except (OSError, ValueError):
        return ""


def _files(words: set[str], cwd: str, folders: set[tuple[str, ...]]) -> list[str]:
    """The text of every file the words name, bare, as a pattern or behind a field, an option or a redirection, looked
    up in the working directory and in each folder the command changes to."""
    names = words | {word[mark.end() :] for word in words for mark in FILE_MARKS.finditer(word)}
    bases = {Path(cwd, *map(_expanded, folder)) for folder in folders | {()}}
    sources = {base / _expanded(name) for base in bases for name in names}
    return [_text(Path(found)) for source in sources for found in (source, *glob(str(source)))]


def _resolved(calls: list[list[str]], command: str) -> list[list[str]]:
    """The calls with each variable the command assigns, or the environment holds, replaced by its value. A token
    variable filled from something nobody can read keeps its name, which is all that tells it is a login."""
    values = dict(os.environ)

    def filled(word: str) -> str:
        return VARIABLE.sub(lambda name: values.get(name[1], name[0]), word)

    for name, value in ASSIGNED.findall(command):
        values[name] = filled(value)
        if github_endpoint.hides_token(name, values[name]):
            del values[name]
    return [[filled(word) for word in words] for words in calls]


def read_calls(command: str) -> Located:
    """The simple commands a command runs, those inside eval or a variable too, each with the folders it changes to; the
    bare words of a command that does not parse."""
    try:
        return revealed(command)
    except ValueError:
        return [(SHELL_BREAKS.split(command), list[str]())]


def _unread_address(command: str) -> bool:
    """Whether a command sends a change to a GitHub address that cannot be read and may name a rule or a repository. The
    command is read as written too, since a token variable inside an address is a part nobody can read."""
    return any(
        _unread_request(words)
        for text in {command, github_endpoint.login_marked(command)}
        for view in github_endpoint.views(text)
        for words in _resolved([found for found, _ in read_calls(view)], view)
    )


def _named_beside(calls: list[list[str]]) -> set[str]:
    """The file names the simple commands of a command mention outside the settings option of curl, which they may
    write."""
    return {
        Path(word.rpartition(">")[2]).name
        for words in calls
        for before, word in zip(["", *words], words, strict=False)
        if not SETTINGS_WORD.fullmatch(before) and not SETTINGS_WORD.match(word) and not ASSIGNED.match(word)
    }


def _hidden_settings(command: str, cwd: str) -> bool:
    """Whether a curl call of a command takes settings from a file that may turn it into a change on GitHub."""
    text = QUOTING.sub("", command)
    if "curl" not in text or not SETTINGS_HINT.search(text):
        return False
    return any(_settings_hide(view, cwd) for view in github_endpoint.views(command))


def _settings_hide(view: str, cwd: str) -> bool:
    """Whether one view of a command holds such a call. A call cut short at a substitution is left to the view that
    folds it."""
    located = read_calls(view)
    calls = _resolved([words for words, _ in located], view)
    folders = _resolved([folder for _, folder in located], view)
    beside = _named_beside(calls)
    return any(
        github_endpoint.hides_in_settings(
            call, Path(cwd, *map(_expanded, folder)), beside, bool(_methods(call) - READS)
        )
        for words, folder in zip(calls, folders, strict=True)
        if words and words[-1][-1:] not in ("$", "<")
        for call in _calls(words, "curl")
    )


def unread_change(command: str, cwd: str = "") -> bool:
    """Whether a command may send a change to GitHub that cannot be read in it, by its address or by a settings file of
    curl. Without a folder the names of files are read from the working directory."""
    return _unread_address(command) or _hidden_settings(command, cwd)


def _unread_request(words: list[str]) -> bool:
    """Whether a simple command sends such a change with gh api or curl. A curl call that carries a GitHub login counts
    as one to GitHub when its whole address is out of sight."""
    api = [call[1:] for call in _calls(words, "gh") if call[:1] == ["api"]]
    curl = _calls(words, "curl")
    requests = [(call, [f"{API_ROOT}/{_endpoint(call).removeprefix(API_ROOT)}"]) for call in api]
    requests += [(call, call) for call in curl]
    return any(_methods(call) - READS and github_endpoint.hides_login_target(call) for call in curl) or any(
        github_endpoint.hides_change(address, methods)
        for methods, addresses in ((_methods(call) - READS, addresses) for call, addresses in requests)
        for address in addresses
    )


def _changes_protection(command: str, cwd: str) -> bool:
    """Whether a command sends a request that changes protection, or calls the GraphQL API and a query in its words, its
    heredocs or a file it names holds a mutation of the list, or the rest of the command names one."""
    pieces = SHELL_BREAKS.split(command)
    calls = read_calls(command)
    judged = _resolved([words for words, _ in calls], command)
    if any(map(_requests_change, judged)):
        return True
    if not any(map(_is_graphql, judged)):
        return False
    forms = [found for found in (*(words for words, _ in calls), *judged) if found[:1] != ["eval"] or len(found) != 2]
    values = {word for found in forms for word in _values(found)}
    words = {word for found in forms for word in found} - values
    named = words | (set(pieces) - {piece for word in values for piece in SHELL_BREAKS.split(word)})
    texts = {*words, *(found[3] for found in HEREDOC.finditer(command))}
    files = _files(named, cwd, {tuple(folders) for _, folders in calls})
    return any(map(_names_change, (*texts, *files))) or _rest_names_change(command, values | set(filter(_query, texts)))


def _values(words: list[str]) -> list[str]:
    """The words of a gh call to the GraphQL API that set a variable of its query, which is a text value."""
    calls = _calls(words, "gh") if _is_graphql(words) else []
    pairs = [pair for call in calls for pair in zip(["", *call], call, strict=False)]
    fields = [(before, word, VARIABLE_FIELD.match(word)) for before, word in pairs]
    return [word for before, word, found in fields if found and (found[1] or FIELD_OPTION.fullmatch(before))]


def _body(text: str) -> object:
    """The JSON value a text holds, or nothing for a text that is no JSON."""
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return None


def _query(text: str) -> str:
    """The GraphQL query a text sends, bare, as a field or in a JSON body, without its text values and comments, or
    nothing for a text that is no whole query."""
    body = _body(text)
    source = str(body.get("query")) if isinstance(body, dict) else QUERY_FIELD.sub("", text)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    query = TEXT_VALUE.sub(" ", source)
    return query if DOCUMENT.fullmatch(query) else ""


def _names_change(text: str) -> bool:
    """Whether a text sends a mutation of the list, names one in a form that is no whole query, or holds a JSON body
    with a query that does not decode."""
    broken = BODY_WITH_QUERY.match(text) and _body(text) is None
    return bool(broken or PROTECTION_MUTATION.search(_query(text) or _unescaped(text)))


def _unescaped(text: str) -> str:
    """A text with its JSON escapes decoded."""
    return WHITESPACE_ESCAPE.sub(" ", UNICODE_ESCAPE.sub(lambda found: chr(int(found[1], 16)), text))


def _rest_names_change(command: str, read: set[str]) -> bool:
    """Whether a command names a mutation of the list outside the texts already read, compared without the quotes and
    backslashes the shell takes away."""
    rest = QUOTING.sub("", _unescaped(command))
    for text in sorted(read, key=len, reverse=True):
        rest = rest.replace(QUOTING.sub("", _unescaped(text)), " ", 1)
    return bool(PROTECTION_MUTATION.search(rest))


def _calls(words: list[str], program: str) -> list[list[str]]:
    """The words after each mention of a program in a simple command, behind a launcher such as xargs too."""
    return [words[at + 1 :] for at, word in enumerate(words) if Path(word).name == program]


def _paths(call: list[str]) -> list[str]:
    """The path of every GitHub API address a call names; a host left in an unknown variable counts as GitHub."""
    return [found[1] for found in map(GITHUB_ADDRESS.fullmatch, call) if found and found[1]]


def _methods(call: list[str]) -> set[str]:
    """The methods a call names, else the one its body options imply. Only short flags that take no value may stand
    before the letter of another, so a header such as -HX-Name names no method."""
    pairs = zip(call, [*call[1:], ""], strict=False)
    named = {(found[1] or after).upper() for word, after in pairs if (found := METHOD.fullmatch(word))}
    sends = any(map(BODY.match, call)) and not any(map(AS_QUERY.match, call))
    return named or {"POST" if sends else "GET"}


def _requests_change(words: list[str]) -> bool:
    """Whether a simple command deletes a repository or writes a ruleset or a branch protection with gh or curl."""
    gh, curl = _calls(words, "gh"), _calls(words, "curl")
    api = [call for call in gh if call[:1] == ["api"]]
    requests = [(_methods(call), _paths(call)) for call in curl]
    requests += [
        (_methods(call), _paths([f"{API_HOST}/{word.removeprefix(API_ROOT)}" for word in call])) for call in api
    ]
    return any(call[:2] == ["repo", "delete"] for call in gh) or any(
        (methods - READS and any(map(PROTECTION_PATH.match, paths)))
        or (any(map(DELETE_OR_UNKNOWN.match, methods)) and any(map(REPOSITORY_PATH.fullmatch, paths)))
        for methods, paths in requests
    )


def _is_graphql(words: list[str]) -> bool:
    """Whether a simple command sends gh api or curl to the GraphQL endpoint of GitHub."""
    gh = any(call[:1] == ["api"] and any(map(GRAPHQL.search, call)) for call in _calls(words, "gh"))
    return gh or any(GRAPHQL.search(path.rstrip("/")) for call in _calls(words, "curl") for path in _paths(call))


def protection_refusal(payload: dict[str, Any]) -> str:
    command, cwd = str((payload.get("tool_input") or {}).get("command")), str(payload.get("cwd") or "")
    if not is_master(payload.get("session_id")):
        return ""
    if PROTECTION.search(command) or _changes_protection(command, cwd):
        return PROTECTION_REFUSAL
    if not unread_change(command, cwd):
        return ""
    from scripts.swarm import hold_expiry
    from scripts.swarm.store import shared_client

    if not hold_expiry.live(shared_client(), "protection_refusal"):
        return ""
    return PROTECTION_REFUSAL if _unread_address(command) else SETTINGS_REFUSAL
