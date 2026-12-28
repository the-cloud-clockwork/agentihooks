"""Judge the address of a GitHub API call that holds a part nobody can read in the command: a variable it never sets,
a substitution or a brace list. Such an address may still name a ruleset, a branch protection, GraphQL or a repository."""

import re
from pathlib import Path

from hooks.context.read_only_shell import _options  # pyright: ignore[reportPrivateUsage]

UNREAD = "\0"
FOLDS = 10
_UNREAD_PART = re.compile(
    r"(?:\$\{[^}]*\}?|\$\([^/]*|\$\w+|\$[@*#?!$-]?|`[^`]*`?|\{(?=[^{}\s]*(?:,|\.\.))[^{}\s]*\}|\0)+"
)
_SUBSTITUTION = re.compile(r"\$\(\([^()]*\)\)|[$<]\([^()]*\)")
_ADDRESS = re.compile(
    r"(?:--url=)?(?:https?://)?(?:[^/@]*@)?(?P<host>api\.github\.com(?::\d+)?|\0)(?P<path>[/\0][^?#]*).*",
    re.IGNORECASE | re.DOTALL,
)
_UNREAD_WHOLE = re.compile(r"(?:https?://)?(?:[^/@]*@)?\0/?(?:[?#].*)?", re.IGNORECASE | re.DOTALL)
LOGIN_MARK = "gho_login"
_LOGIN = re.compile(r"(?<![A-Za-z0-9])(?:gh[oprsu]|github_pat)_\w")
_TOKEN_READ = re.compile(
    r"\$\((?:(?!\bgh\s)[^()])*+gh\s++auth\s++token\b[^()]*+\)|`(?:(?!\bgh\s)[^`])*+gh\s++auth\s++token\b[^`]*+`"
    r"|\$\{?(?=\w*?(?:(?<![a-z])GH_|GITHUB))\w*(?:TOKEN|PAT)\b\}?",
    re.IGNORECASE,
)
_TOKEN_VARIABLE = re.compile(r"\$\{?\w*(?:TOKEN|PAT)\b", re.IGNORECASE)
_AUTHORIZATION = re.compile(r"\s*authorization\s*:", re.IGNORECASE)
_USER_PART = re.compile(r"(?:https?://)?[^/?#@]*@", re.IGNORECASE)
_LOGIN_FILES = frozenset({"-n", "--netrc", "--netrc-optional", "--netrc-file", "-K", "--config"})
_EXPANDED_LOGINS = frozenset({"--expand-header", "--expand-user", "--expand-oauth2-bearer"})
_BODY = re.compile(r"-[dFT]|--(?:data(?:-[a-z]+)?|form(?:-string)?|json|upload-file)")
_CURL_LETTERS = "AbcCdDeEFhHKmoPQrtTuUwxXyYz"
_CURL_VALUES = frozenset(
    f"--{name}"
    for name in (
        "abstract-unix-socket alt-svc aws-sigv4 cacert capath cert cert-type ciphers config connect-timeout connect-to "
        "continue-at cookie cookie-jar create-file-mode crlfile curves data data-ascii data-binary data-raw "
        "data-urlencode delegation dns-interface dns-ipv4-addr dns-ipv6-addr dns-servers doh-url dump-header ech "
        "egd-file engine etag-compare etag-save expect100-timeout form form-string ftp-account ftp-alternative-to-user "
        "ftp-method ftp-port ftp-ssl-ccc-mode happy-eyeballs-timeout-ms haproxy-clientip header help hostpubmd5 "
        "hostpubsha256 hsts httpsig-algo httpsig-headers httpsig-key httpsig-keyid interface ip-tos ipfs-gateway json "
        "keepalive-cnt keepalive-time key key-type knownhosts krb libcurl limit-rate local-port login-options mail-auth "
        "mail-from mail-rcpt max-filesize max-redirs max-time netrc-file noproxy oauth2-bearer output output-dir "
        "parallel-max parallel-max-host pass pinnedpubkey preproxy proto proto-default proto-redir proxy proxy-cacert "
        "proxy-capath proxy-cert proxy-cert-type proxy-ciphers proxy-crlfile proxy-header proxy-key proxy-key-type "
        "proxy-pass proxy-pinnedpubkey proxy-service-name proxy-tls13-ciphers proxy-tlsauthtype proxy-tlspassword "
        "proxy-tlsuser proxy-user proxy1.0 pubkey quote random-file range rate referer request request-target resolve "
        "retry retry-delay retry-max-time sasl-authzid service-name sigalgs socks4 socks4a socks5 socks5-gssapi-service "
        "socks5-hostname speed-limit speed-time ssl-sessions stderr telnet-option tftp-blksize time-cond tls-max "
        "tls13-ciphers tlsauthtype tlspassword tlsuser trace trace-ascii trace-config unix-socket upload-file "
        "upload-flags url url-query user user-agent variable vlan-priority write-out"
    ).split()
)
_REDIRECTION = re.compile(r"(?:\d*|&)[<>]")
_SETTINGS_OPTIONS = frozenset({"-K", "--config", "--expand-config"})
_SETTINGS_BYTES = 65536
_SETTING = re.compile(r"(?P<name>-\S+|[^\s=:]+)[\s=:]*(?P<value>.*)")
_QUOTED_SETTING = re.compile(r'"((?:\\.|[^"\\])*)')
_CHANGING_SETTINGS = ("--request-target", "--data", "--form", "--json", "--upload-file", "--config")
_AS_QUERY = frozenset({"-G", "--get"})
_QUERY_ENDS = frozenset({"-:", "--next", "--no-get"})
_DATA = re.compile(r"-d|--data(?:-[a-z]+)?")
_HOST = re.compile(r"(?:https?://)?(?:[^/@]*@)?api\.github\.com(?![\w.-])", re.IGNORECASE)
READS = frozenset({"GET", "HEAD"})
_NUMBER = re.compile(r"[\d\0]+")
_RULES = ("rulesets", "branches", "protection")
_ROOTS = {"repos": 3, "repositories": 2, "orgs": 2, "organizations": 2, "enterprises": 2}


def views(command: str) -> list[str]:
    """The command, then the command with its innermost substitutions folded into one unreadable character, again and
    again, so an option behind a substitution stays with its call."""
    found = [command]
    while len(found) <= FOLDS and (folded := _SUBSTITUTION.sub(UNREAD, found[-1])) != found[-1]:
        found.append(folded)
    return found


def _may_be(part: str, word: str) -> bool:
    """Whether a part of a path, with any text in place of what cannot be read, is this word."""
    return bool(re.fullmatch(".*".join(map(re.escape, part.split(UNREAD))), word))


def _tails(parts: list[str]) -> list[list[str]]:
    """What may stand behind the repository or the organization a path names. A variable alone may hold an owner and a
    repository, and one that starts the path may hold every part up to the resource."""
    first, loose = parts[0], parts[3:]
    if first in _RULES:
        return [parts]
    tails = [parts[size:] for root, size in _ROOTS.items() if _may_be(first, root)]
    if first == UNREAD:
        tails = [parts[1:], *(_tails(parts[1:]) if parts[1:2] not in ([], [UNREAD]) else [])]
    elif first == "repos" and parts[1:2] == [UNREAD] and parts[2:] and UNREAD not in parts[2]:
        tails = [parts[2:]]
    else:
        return tails
    return tails + [loose] * (len(loose) == 2 or loose[:1] in (["rulesets"], ["branches"]))


def _may_name_rule(tail: list[str]) -> bool:
    """Whether the parts behind a repository may name one ruleset or the protection of a branch."""
    head, rest = tail[0], tail[1:]
    if not rest:
        rule = _NUMBER.fullmatch(head) or any(_may_be(head, word) for word in _RULES)
        return head == "protection" or head.isdigit() or bool(UNREAD in head and rule)
    if head == "protection" or (_may_be(head, "rulesets") and _NUMBER.fullmatch(rest[0])):
        return True
    if head == UNREAD and _may_name_rule(rest):
        return True
    protected = UNREAD in rest[-1] or any(_may_be(part, "protection") for part in rest[1:])
    return _may_be(head, "branches") and protected


def hides_change(address: str, methods: set[str]) -> bool:
    """Whether a call with these writing methods goes to a GitHub address that cannot be read whole and may name a
    rule, GraphQL or, unless it only edits settings, a repository. A host in a variable counts when the path behind it
    starts as a path of GitHub does."""
    found = _ADDRESS.fullmatch(_UNREAD_PART.sub(UNREAD, address))
    parts = [part for part in found["path"].split("/") if part] if found and methods else []
    if not found or UNREAD not in "".join(parts) or (found["host"] == UNREAD and UNREAD in parts[0]):
        return False
    if len(parts) == 1 and _may_be(parts[0], "graphql"):
        return True
    return any(_may_name_rule(tail) if tail else methods != {"PATCH"} for tail in _tails(parts))


def login_marked(command: str) -> str:
    """The command with each GitHub token it reads from a variable or from gh written as a mark that no variable of the
    environment replaces."""
    return _TOKEN_READ.sub(LOGIN_MARK, command)


def hides_token(name: str, value: str) -> bool:
    """Whether a variable is a token by its name and holds a value the command does not spell out."""
    return bool(_TOKEN_VARIABLE.fullmatch(f"${name}")) and _UNREAD_PART.sub(UNREAD, value) == UNREAD


def _hides_login(options: list[tuple[str, str]]) -> bool:
    """Whether curl reads its login from a file, which stays unopened here, or takes it from a token variable
    whose value the command does not spell out."""
    names = {name for name, _ in options}
    headers = [value for name, value in options if name in ("-H", "--header")]
    variables = [value.partition("=")[0] for name, value in options if name == "--variable"]
    stored = names & _EXPANDED_LOGINS and any("@" in variable for variable in variables)
    if stored or names & _LOGIN_FILES or any(header[:1] == "@" for header in headers):
        return True
    logins = [value for name, value in options if name in ("-u", "--user", "--oauth2-bearer")]
    logins += filter(_AUTHORIZATION.match, headers)
    logins += [found[0] for name, value in options if name in ("", "--url") and (found := _USER_PART.match(value))]
    return any(map(_TOKEN_VARIABLE.search, logins))


def _addresses(options: list[tuple[str, str]]) -> list[str]:
    """The addresses among the options and operands of a curl call, without its redirections."""
    pairs = zip([("", ""), *options], options, strict=False)
    return [
        value
        for (option, before), (name, value) in pairs
        if name == "--url"
        or (not name and not _REDIRECTION.match(value) and (option or before[-1:] not in ("<", ">", "&")))
    ]


def hides_login_target(call: list[str]) -> bool:
    """Whether the words after curl carry a login that is, or may be, one of GitHub, outside the body they send, and
    name an address that is held whole in something the command does not spell out."""
    options = _options(["curl", *call], _CURL_LETTERS, _CURL_VALUES)
    plain = any(_LOGIN.search(value) for name, value in options if not _BODY.fullmatch(name))
    if not plain and not _hides_login(options):
        return False
    return any(_UNREAD_WHOLE.fullmatch(_UNREAD_PART.sub(UNREAD, address)) for address in _addresses(options))


def _setting(line: str) -> list[tuple[str, str]]:
    """The options one line of a curl settings file gives, a value built from a curl variable as an unread one."""
    found = _SETTING.match(line.strip())
    if not found or line.lstrip()[:1] == "#":
        return []
    name, value = found["name"], found["value"]
    name = name if name[:1] == "-" else f"--{name}"
    if quoted := _QUOTED_SETTING.match(value):
        value = re.sub(r"\\(.)", r"\1", quoted[1])
    else:
        value = value.partition(" ")[0].partition("\t")[0]
    if name.startswith("--expand-"):
        name, value = f"--{name.removeprefix('--expand-')}", UNREAD
    return _options(["curl", name, *([value] if value else [])], _CURL_LETTERS, _CURL_VALUES)


def _settings(name: str, folder: Path) -> list[tuple[str, str]] | None:
    """The options a curl settings file gives, or None for a name that is no small regular file."""
    try:
        source = folder / Path(name).expanduser()
        if name == "-" or source.parts[1:2] in (("dev",), ("proc",)) or not source.is_file():
            return None
        if source.stat().st_size > _SETTINGS_BYTES:
            return None
        text = source.read_text("utf-8-sig", errors="replace")
    except (OSError, ValueError, RuntimeError):
        return None
    return [option for line in text.split("\n") for option in _setting(line)]


def _may_write(name: str, value: str) -> bool:
    """Whether an option of a settings file is more than a part of a plain read. Curl takes the start of a long name
    for the whole name."""
    if name == "-X" or (len(name) > 2 and "--request".startswith(name)):
        return value.upper() not in READS
    changing = any(option.startswith(name) for option in _CHANGING_SETTINGS)
    return bool(_BODY.fullmatch(name)) or name == "-K" or (len(name) > 2 and changing)


def _on_github(address: str) -> bool:
    """Whether an address is on GitHub, is out of sight, or has its host out of sight before a path of GitHub."""
    read = _UNREAD_PART.sub(UNREAD, address)
    if _UNREAD_WHOLE.fullmatch(read) or _HOST.match(read):
        return True
    found = _ADDRESS.fullmatch(read)
    first = found["path"].lstrip("/").partition("/")[0] if found else ""
    return first in (*_ROOTS, *_RULES, "graphql")


def hides_in_settings(call: list[str], folder: Path, named: set[str], writes: bool) -> bool:
    """Whether the words after curl name a settings file that may turn the call into a change on GitHub: one that
    cannot be read, that the rest of the command names too and so may write, or that holds more than a plain read, or
    one that gives the address of a call the command makes a write."""
    options = _options(["curl", *call], _CURL_LETTERS, _CURL_VALUES)
    files = [value for name, value in options if name in _SETTINGS_OPTIONS]
    if not files:
        return False
    read = [None if Path(file).name in named else _settings(file, folder) for file in files]
    settings = [option for found in read for option in found or []]
    plain, given = _addresses(options), _addresses(settings)
    used = {name for name, _ in (*options, *settings)}
    queried = bool(used & _AS_QUERY) and not used & _QUERY_ENDS
    changes = [name for name, value in settings if _may_write(name, value)]
    if None in read or any(not (queried and _DATA.fullmatch(name)) for name in changes):
        return not (plain if None in read else [*plain, *given]) or any(map(_on_github, [*plain, *given]))
    return writes and any(map(_on_github, given))
