"""Judge the address of a GitHub API call that holds a part nobody can read in the command: a variable it never sets,
a substitution or a brace list. Such an address may still name a ruleset, a branch protection, GraphQL or a repository."""

import re

UNREAD = "\0"
FOLDS = 10
_UNREAD_PART = re.compile(
    r"(?:\$\{[^}]*\}?|\$\([^/]*|\$\w+|\$[@*#?!$-]?|`[^`]*`?|\{(?=[^{}\s]*(?:,|\.\.))[^{}\s]*\}|\0)+"
)
_SUBSTITUTION = re.compile(r"\$\(\([^()]*\)\)|\$\([^()]*\)")
_ADDRESS = re.compile(
    r"(?:--url=)?(?:https?://)?(?:[^/@]*@)?(?P<host>api\.github\.com(?::\d+)?|\0)(?P<path>[/\0][^?#]*).*",
    re.IGNORECASE | re.DOTALL,
)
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
