"""Artifact and cache primitives for protected recipes.

A transfer step names a native artifact or cache action, or a reviewed composite run from the protected checkout.
Each identity takes a closed set of inputs: names, keys and paths are protected literals, transfers stay inside the
execution root, downloads read the current run only, and retention and retry budgets stay bounded. Composites that
default to the workspace root, where the execution layout keeps its checkouts, must name the execution root instead.
"""

import re
from collections.abc import Callable, Mapping

ROOT = "source"
UPLOAD = "actions/upload-artifact@v4"
DOWNLOAD = "actions/download-artifact@v8.0.2"
RESTORE = "actions/cache/restore@v4"
SAVE = "actions/cache/save@v4"
NATIVE = frozenset({UPLOAD, DOWNLOAD, RESTORE, SAVE})
BASE = "${{ needs.admission.outputs.base }}"
VERSION = re.compile(r"3\.\d{1,2}")
EXPRESSIONS = frozenset(
    {
        "${{ runner.os }}",
        "${{ runner.arch }}",
        "${{ github.run_id }}",
        "${{ github.run_attempt }}",
        "${{ needs.admission.outputs.commit }}",
    }
)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
PATTERN = re.compile(r"[A-Za-z0-9*?\[][A-Za-z0-9*?\[\]._-]{0,99}")
SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
GLOB = re.compile(r"[A-Za-z0-9_.*?\[\]-]+")
FILE = re.compile(r"[A-Za-z0-9_.-]+")
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
KEY_TEXT = re.compile(r"[A-Za-z0-9._-]*")
HASHED = re.compile(r"\$\{\{ hashFiles\((.+)\) \}\}")
KEY_LENGTH = 512
Check = Callable[[object], None]


def _flag(value: object) -> None:
    if not isinstance(value, bool):
        raise ValueError("Transfer switches are booleans")


def _within(low: int, high: int) -> Check:
    def check(value: object) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"Transfer bounds stay within {low} to {high}")

    return check


def _missing(value: object) -> None:
    if value not in ("error", "warn", "ignore"):
        raise ValueError("A missing upload is an error, a warning or ignored")


def _name(value: object) -> None:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError(f"Artifact names are protected literals: {value}")


def _patterns(value: object) -> None:
    if not isinstance(value, str) or not all(PATTERN.fullmatch(line) for line in value.split("\n")):
        raise ValueError(f"Artifact patterns are protected literals: {value}")


def _root(value: object) -> None:
    if value != f"{ROOT}/":
        raise ValueError(f"Workspace root composites read the execution root {ROOT}/ only")


def _base(value: object) -> None:
    if value not in ("", BASE):
        raise ValueError(f"An input key base is the admitted base commit {BASE}")


def _version(value: object) -> None:
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("A test environment key names a literal Python version")


def _literal(value: object) -> None:
    if not isinstance(value, str) or len(value) > 200 or "${{" in value:
        raise ValueError("An input key environment is protected literal text")


def _command(value: object) -> None:
    if not isinstance(value, str) or not value.strip() or "${{" in value:
        raise ValueError("A transfer check is protected command text")


def _inside(value: str, segment: re.Pattern[str]) -> bool:
    parts = value.split("/")
    return parts[0] == ROOT and all(part not in (".", "..") and segment.fullmatch(part) for part in parts[1:])


def _destination(value: object) -> None:
    if not isinstance(value, str) or not _inside(value, SEGMENT):
        raise ValueError(f"Transfers land inside the execution root: {value}")


def _sources(value: object) -> None:
    if not isinstance(value, str) or not all(_inside(line.removeprefix("!"), GLOB) for line in value.split("\n")):
        raise ValueError(f"Transfers read and restore inside the execution root: {value}")


def _hashed(expression: str) -> bool:
    found = HASHED.fullmatch(expression)
    paths = found[1].split(", ") if found else []
    return bool(paths) and all(
        len(path) > 2 and path[0] == path[-1] == "'" and _inside(path[1:-1], FILE) for path in paths
    )


def _key(value: object) -> None:
    if not isinstance(value, str) or len(value) > KEY_LENGTH:
        raise ValueError(f"Cache keys are protected text of at most {KEY_LENGTH} characters")
    literals = EXPRESSION.split(value)
    if not literals[0] or not all(KEY_TEXT.fullmatch(literal) for literal in literals):
        raise ValueError(f"Cache keys start with a literal family and hold no open expression: {value}")
    for expression in EXPRESSION.findall(value):
        if expression not in EXPRESSIONS and not _hashed(expression):
            raise ValueError(f"Cache keys read protected values and execution root hashes only: {expression}")


def _restore_keys(value: object) -> None:
    if not isinstance(value, str):
        raise ValueError("Restore keys are protected text")
    for key in value.split("\n"):
        _key(key)


RETENTION = _within(1, 90)
BUDGET = _within(1, 120)
UPLOADS: dict[str, Check] = {
    "name": _name,
    "path": _sources,
    "retention-days": RETENTION,
    "include-hidden-files": _flag,
    "if-no-files-found": _missing,
}
SHAPES: dict[str, tuple[frozenset[str], dict[str, Check]]] = {
    UPLOAD: (frozenset({"name", "path", "retention-days"}), UPLOADS | {"overwrite": _flag}),
    DOWNLOAD: (
        frozenset({"path"}),
        {"name": _name, "pattern": _patterns, "path": _destination, "merge-multiple": _flag},
    ),
    RESTORE: (
        frozenset({"key", "path"}),
        {
            "key": _key,
            "path": _sources,
            "restore-keys": _restore_keys,
            "lookup-only": _flag,
            "fail-on-cache-miss": _flag,
        },
    ),
    SAVE: (frozenset({"key", "path"}), {"key": _key, "path": _sources}),
    ".github/actions/retry-upload": (
        frozenset({"name", "path", "retention-days"}),
        UPLOADS | {"attempt-seconds": BUDGET, "settle-seconds": BUDGET, "after-cancel": _flag},
    ),
    ".github/actions/retry-download": (
        frozenset({"name", "path"}),
        {"name": _name, "path": _destination, "verify": _command},
    ),
    ".github/actions/pattern-download": (
        frozenset({"pattern", "path"}),
        {"pattern": _patterns, "path": _destination, "separate": _flag},
    ),
    ".github/actions/retry-cache": (
        frozenset({"key", "path", "fail-on-cache-miss"}),
        {"key": _key, "path": _sources, "fail-on-cache-miss": _flag},
    ),
    ".github/actions/await-download": (frozenset({"name", "path"}), {"name": _name, "path": _destination}),
    ".github/actions/input-key": (
        frozenset({"job", "root"}),
        {"job": _name, "base": _base, "environment": _literal, "root": _root},
    ),
    ".github/actions/test-env-key": (
        frozenset({"python-version", "root"}),
        {"python-version": _version, "root": _root},
    ),
    ".github/actions/browser-cache": (frozenset(), {}),
    ".github/actions/input-key/save": (frozenset({"key"}), {"key": _key}),
}


def check(identity: str, inputs: Mapping[str, object], reviewed: bool) -> None:
    """Refuse a transfer step that could move bytes across runs, recipes or protected code.

    identity is a native action or a repository relative composite path; reviewed is true for native actions and
    for composites resolved from the protected checkout. Steps outside the transfer catalogue pass unchanged.
    """
    shape = SHAPES.get(identity)
    if shape is None:
        return
    required, checks = shape
    if not reviewed:
        raise ValueError(f"{identity} runs only from the protected checkout")
    if set(inputs) - set(checks) or required - set(inputs):
        raise ValueError(f"{identity} takes exactly its declared inputs: {', '.join(sorted(checks))}")
    for name, value in inputs.items():
        checks[name](value)
    if identity == DOWNLOAD and ("name" in inputs) == ("pattern" in inputs):
        raise ValueError("A download names one artifact or one pattern")
    restores = str(inputs.get("restore-keys", "")).split("\n") if "restore-keys" in inputs else []
    key = str(inputs.get("key", ""))
    family = EXPRESSION.split(key)[0]
    if not all(key.startswith(restore) and restore.startswith(family) for restore in restores):
        raise ValueError("Restore keys are prefixes of their cache key that keep its literal family")
