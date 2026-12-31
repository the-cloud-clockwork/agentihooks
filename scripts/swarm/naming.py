"""Swarm agent names, `<type>@<code>-<number>`: the swarm code behind them and the registry that keeps both.

The only module that builds or parses an agent name. The code is six hex characters minted once per swarm; the number
counts each type on its own within the swarm and is never reused. Names the swarm gave before this scheme,
`<slug>-<lane>-<n>`, are still recognised so live agents keep working until they retire.
"""

import json
import logging
import re
import secrets
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property, partial
from pathlib import Path
from typing import Any

from scripts.events import state
from scripts.swarm.keyspace import ROOT
from scripts.swarm.name_state import BUCKET as NAMES_BUCKET
from scripts.swarm.name_state import KEEP, NameState, NamingError, read_many, row, state_key

PREFIX = f"{ROOT}:names"
TYPES = {
    "master": "master",
    "slave": "slave",
    "eng": "engineer",
    "ci": "ci",
    "plan": "planner",
    "dispatch": "dispatcher",
    "review": "reviewer",
    "expert": "expert",
}
LANES = {kind: lane for lane, kind in TYPES.items()}
OPERATOR = "operator"
_KINDS = "|".join(TYPES.values())
NAME_RE = re.compile(rf"({_KINDS})@([0-9a-f]{{6}})-(\d{{4,}})")
MASTER_KINDS = ("master", "slave")
SEAT_RE = re.compile(rf"(?:{'|'.join(MASTER_KINDS)})-(?:[2-9]|[1-9]\d+)@[0-9a-f]{{6}}-\d{{4,}}")
LEGACY_RE = re.compile(r"(.+)-(eng|ci|master)-\d+")
CODE_RE = re.compile(r"[0-9a-f]{6}")
SWARM_RE = re.compile(r"swarm@([0-9a-f]{6})")
MINT_ATTEMPTS = 20
NAMES_PAGE = 500
SPAWN_FIELDS = ("type", "number", "code", "swarm", "session_id", "spawned_at", "retired_at")
UNBOUND_SESSION = ""
NOT_RETIRED = 0
_BASE = rf"(?:(?:{_KINDS})-[0-9a-f]{{6}}-\d{{4,}}|session-[0-9a-f]{{8}})"
_REPO = r"[a-z0-9][a-z0-9._-]*"
PROOF_RE = re.compile(r"proof-[0-9a-f]{6}-[a-z0-9]+-\d+")
PATTERNS = {
    "agent": NAME_RE,
    "pane": re.compile(rf"(?:{_KINDS})-[0-9a-f]{{6}}-\d{{4,}}"),
    "space": re.compile(rf"{_REPO}-[0-9a-f]{{6}}|{PROOF_RE.pattern}"),
    "worktree": re.compile(rf"{_BASE}(?:-\d+)?"),
    "tmp": re.compile(rf"{_BASE}-tmp-\d+"),
    "scratch": re.compile(rf"{_REPO}/(?:[a-z][a-z0-9._-]*-[a-z0-9]+|{_BASE})"),
    "plan_slug": re.compile(r"[a-z0-9-]+-\d{4}-\d{2}-\d{2}"),
    "small_slug": re.compile(rf"small-{_BASE}"),
    "proof_slug": PROOF_RE,
    "demo_slug": re.compile(r"doctor-demo-\d{20}"),
}
SLUG_KINDS = ("plan_slug", "small_slug", "proof_slug", "demo_slug")
CODE_SWARM_KINDS = ("proof_slug", "demo_slug")
SWARM_NAME_RE = re.compile(r"[a-z]+(-[a-z]+)?-swarm")
SWARM_NAME_RULE = (
    "a swarm name is one or two lowercase words joined by a dash and ending in swarm, such as rig-grade-swarm or "
    "dating-swarm"
)
SUGGESTION_SKIP = frozenset(
    {"a", "an", "and", "by", "for", "from", "in", "into", "of", "on", "or", "plan", "swarm", "the", "to", "with"}
)
SUGGESTION_FALLBACK = ("new", "next", "work", "build")
SWARM_INIT = "agentihooks swarm init <name> --plan <file> --repo <dir>"


@dataclass(frozen=True)
class AgentName:
    kind: str
    code: str
    number: int

    @property
    def lane(self):
        return LANES[self.kind]

    def __str__(self):
        return build(self.kind, self.code, self.number)


def build(kind: str, code: str, number: int) -> str:
    if kind not in LANES or not CODE_RE.fullmatch(code) or number < 1:
        raise NamingError(f"no agent name for type {kind!r}, code {code!r}, number {number!r}")
    return f"{kind}@{code}-{number:04d}"


def parse(name):
    found = NAME_RE.fullmatch(name or "")
    return AgentName(found.group(1), found.group(2), int(found.group(3))) if found else None


def swarm_name(code):
    """The swarm's own name, `swarm@<code>` as its agents' names; empty before the swarm holds a code. The code is
    minted once and never replaced, so the name never changes."""
    return f"swarm@{code}" if code else ""


def swarm_code(name):
    found = SWARM_RE.fullmatch(name)
    return found.group(1) if found else ""


def legacy_slug(name):
    found = LEGACY_RE.fullmatch(name or "")
    return found.group(1) if found else ""


def lane_of(name: str) -> str:
    """The lane an agent name belongs to (eng, ci or master), '' for anything that is not an agent name."""
    parsed = parse(name)
    if parsed:
        return parsed.lane
    found = LEGACY_RE.fullmatch(name or "")
    return found.group(2) if found else ""


def master_lane(name: str) -> bool:
    """Whether a name is a master or slave agent's whole swarm name, such as master@a1b2c3-0001, or a numbered
    master or slave seat address, such as master-2@a1b2c3-0001."""
    found = NAME_RE.fullmatch(name)
    return (found is not None and found.group(1) in MASTER_KINDS) or SEAT_RE.fullmatch(name) is not None


def space(repo, code, slug=""):
    """The herdr workspace label: a proof swarm's own slug, else the git repository's name and the swarm code."""
    return slug if PROOF_RE.fullmatch(slug) else f"{repo_name(repo)}-{code}"


def plain(name: str) -> str:
    """The name for places that refuse an at sign: git branches, worktree folders and herdr agent names."""
    return name.replace("@", "-")


def _clean(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def pane_label(title: str) -> str:
    return _clean(title) or "pane"


def seat_label(lane: str, index: int) -> str:
    if lane not in TYPES or type(index) is not int or index < 1:
        raise NamingError("a seat needs a known lane and a positive integer")
    return lane if lane in {"master", "dispatch", "slave"} and index == 1 else f"{lane}-{index}"


def repo_name(path: Path | str) -> str:
    """The git repository holding path, the same from its primary checkout or any worktree; the folder outside git."""
    try:
        found = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        found = ""
    common = Path(found)
    return _clean(common.parent.name if common.name == ".git" else Path(path).name) or "repo"


def session_folder(session: str) -> str:
    """`session-` and the first eight hex characters of a session id."""
    found = re.sub(r"[^0-9a-f]", "", session.lower())
    if len(found) < 8:
        raise NamingError("no swarm agent name and no session id: names are built from the session that asks")
    return f"session-{found[:8]}"


def session_base(environ: Mapping[str, str], session: str = "") -> str:
    """The plain name of the swarm agent this session is, else session- and the first eight of its session id."""
    agent = parse(environ.get("AGENTIHOOKS_AGENT_NAME"))
    if agent:
        return plain(str(agent))
    return session_folder(session or environ.get("CLAUDE_CODE_SESSION_ID", ""))


def _first_free(names, taken):
    """The first of names not taken; names must hold one more candidate than taken, so one is always free."""
    return next(name for name in names if name not in taken)


def worktree(environ, taken=()):
    base, taken = session_base(environ), set(taken)
    return _first_free([base, *(f"{base}-{n}" for n in range(2, len(taken) + 2))], taken)


def tmp_worktree(environ, taken=()):
    base, taken = session_base(environ), set(taken)
    return _first_free([f"{base}-tmp-{n}" for n in range(1, len(taken) + 2)], taken)


def is_worktree(name, environ, tmp=False):
    base = re.escape(session_base(environ))
    return re.fullmatch(rf"{base}-tmp-\d+" if tmp else rf"{base}(?:-\d+)?", name) is not None


def _task_folder(environ: Mapping[str, str]) -> str:
    swarm, task = environ.get("AGENTIHOOKS_SWARM") or "", environ.get("AGENTIHOOKS_SWARM_TASK") or ""
    return scratch_folder(swarm, task) if swarm and _clean(task) else ""


def scratch(environ: Mapping[str, str], cwd: Path | str, session: str = "") -> str:
    """`<repo>/<swarm>-<task>` for a swarm task, else `<repo>/<session base>`."""
    return f"{repo_name(cwd)}/{_task_folder(environ) or session_base(environ, session)}"


def own_scratch(environ: Mapping[str, str], cwd: Path | str, session: str) -> str:
    """The scratch folder of one session alone: its own, or the folder of its session below the one it shares."""
    shared, own = scratch(environ, cwd, session), session_folder(session)
    return shared if shared.endswith(f"/{own}") else f"{shared}/{own}"


def scratch_folder(swarm, task):
    return f"{_clean(swarm)}-{_clean(task)}"


def plan_slug(plan, date):
    stem = _clean(Path(plan).stem) or "plan"
    return f"{stem}-{_clean(date)}"


def small_slug(environ):
    return f"small-{session_base(environ)}"


def proof_slug(environ, taken=()):
    """`proof-<swarm code>-<task>-<n>`, from the swarm agent asking and its task."""
    agent = parse(environ.get("AGENTIHOOKS_AGENT_NAME"))
    task = re.sub(r"[^a-z0-9]", "", environ.get("AGENTIHOOKS_SWARM_TASK", "").lower())
    if not agent or not task:
        raise NamingError("a proof swarm is named from its swarm agent and task: create it from a swarm task session")
    taken = set(taken)
    return _first_free([f"proof-{agent.code}-{task}-{n}" for n in range(1, len(taken) + 2)], taken)


def is_built_slug(slug):
    return any(PATTERNS[kind].fullmatch(slug or "") for kind in SLUG_KINDS)


def is_code_named_swarm(slug):
    return any(PATTERNS[kind].fullmatch(slug) for kind in CODE_SWARM_KINDS)


def swarm_name_problem(name, taken=()):
    """Why NAME cannot name a new swarm; an empty string when it can."""
    if not name:
        return "a swarm needs a name"
    if not SWARM_NAME_RE.fullmatch(name):
        return f"{name} breaks the swarm name rule"
    return f"{name} is taken" if name in taken else ""


def swarm_name_suggestions(title, taken=(), count=2):
    """COUNT free swarm names built from the words of a plan title."""
    words = [word for word in re.findall(r"[a-z]+", str(title).lower()) if word not in SUGGESTION_SKIP]
    pairs = [f"{first}-{second}" for first, second in zip(words, words[1:])]
    stems = [*pairs[:1], *words, *pairs[1:], *SUGGESTION_FALLBACK]
    found = []
    for name in (f"{stem}-swarm" for stem in stems):
        if name not in found and not swarm_name_problem(name, taken):
            found.append(name)
    return found[:count]


def _mint():
    return secrets.token_hex(3)


def _record(slug, code, ledger, repo):
    return {"swarm": slug, "name": swarm_name(code), "ledger": ledger, "repo": repo}


def _unless_held(value):
    return lambda found: KEEP if found is not None else value


def unaliased(name: str) -> bool:
    """Whether no alias is ever held for name on the bus: alias refuses every name with an at sign, as agents and seats
    have. Redis may hold one from before the names state store."""
    return "@" in name and state.backend(bucket=NAMES_BUCKET) != "redis"


def registry() -> "NameRegistry | None":
    if state.backend(bucket=NAMES_BUCKET) != "redis":
        return NameRegistry(None)
    from scripts.swarm.store import shared_client

    redis = shared_client()
    return NameRegistry(redis) if redis is not None else None


def resolve_name(name):
    names = registry()
    return names.resolve(name) if names is not None else name


def resolve_names(names):
    found = registry()
    return found.resolve_many(names) if found is not None else {name: name for name in names}


def addresses(name):
    names = registry()
    if names is None:
        return [name]
    return [names.resolve(name), *names.aliases(name)]


class NameRegistry:
    """Global: each swarm code with its swarm, ledger and repo, and each name with its type, number, session and
    spawn and retire times."""

    def __init__(self, redis, mint=None):
        self.redis, self.mint = redis, mint or (lambda: _mint())

    @cached_property
    def names_state(self) -> NameState:
        return NameState(self.redis)

    @staticmethod
    def key(*parts):
        return ":".join((PREFIX, *parts))

    def watched(self, *parts: str) -> list[str]:
        return self.names_state.watched(self.key(*parts))

    def revisions(self, *pairs: tuple[str, str]) -> tuple[int, ...]:
        """The store revisions of pairs, without the aliases that no name of theirs can have."""
        asked = [(kind, part) for kind, part in pairs if kind != "alias" or not unaliased(part)]
        return self.names_state.revisions(*asked) if asked else ()

    def _legacy_alias(self, name):
        return lambda client: client.get(self.key("alias", name))

    def _legacy_aliases_of(self, name):
        return lambda client: sorted(client.smembers(self.key("aliases-of", name)))

    def _alias_of(self, name: str, reader: Any = None) -> str | None:
        if unaliased(name):
            return None
        return self.names_state.get("alias", name, self._legacy_alias(name), reader)

    def _amend_aliases_of(self, name, change):
        self.names_state.amend("aliases-of", name, change, self._legacy_aliases_of(name))

    def resolve(self, name: str, reader: Any = None) -> str:
        try:
            return self._alias_of(name, reader) or name
        except state.unavailable() as exc:
            logging.getLogger(__name__).warning("alias lookup failed for %s: %s", name, exc)
            return name

    def resolve_many(self, names: list[str]) -> dict[str, str]:
        current = {name: name for name in names}
        asked = [name for name in current if not unaliased(name)]
        if not asked:
            return current
        try:
            found = self.names_state.get_many(
                "alias", asked, lambda client, missing: client.mget([self.key("alias", name) for name in missing])
            )
        except state.unavailable() as exc:
            logging.getLogger(__name__).warning("alias lookup failed for %d names: %s", len(asked), exc)
            return current
        return current | {name: alias or name for name, alias in zip(asked, found)}

    def slugs_of(self, names):
        resolved = self.resolve_many(names)
        parsed = {name: parse(current) for name, current in resolved.items()}
        codes = sorted({found.code for found in parsed.values() if found})
        rows = self.names_state.get_many(
            "codes",
            codes,
            lambda client, missing: [
                json.loads(row) if row else None for row in client.hmget(self.key("codes"), missing)
            ],
        )
        swarms = {code: (row or {}).get("swarm", "") for code, row in zip(codes, rows)}
        return {name: swarms[found.code] if found else legacy_slug(resolved[name]) for name, found in parsed.items()}

    def alias(self, old: str, new: str) -> None:
        """Records the alias membership before the alias itself, so a reader that finds the alias finds its owner's
        list holding it."""
        new = self.resolve(new)
        if old == new:
            return
        if not self.entry(new):
            raise NamingError(f"no registered agent {new}")
        if unaliased(old) or self.names_state.get("name", old, self._legacy_name(old)) is not None:
            raise NamingError(f"registered name {old} cannot be an alias")

        def point(held):
            if held and held != new:
                raise NamingError(f"alias {old} already belongs to {held}")
            return KEEP if held == new else new

        point(self._alias_of(old))
        self._amend_aliases_of(new, lambda held: sorted({*(held or []), old}))
        try:
            self.names_state.amend("alias", old, point, self._legacy_alias(old))
        except NamingError:
            self._amend_aliases_of(new, lambda held: [kept for kept in held or [] if kept != old])
            raise

    def aliases(self, name: str, reader: Any = None) -> list[str]:
        return self.aliases_at(self.resolve(name, reader), reader)[0]

    def aliases_at(self, name: str, reader: Any = None) -> tuple[list[str], tuple[int, ...]]:
        """The aliases of a current name and, from the same read, what revisions gives for their list."""
        held, revisions = self.names_state.read("aliases-of", name, self._legacy_aliases_of(name), reader)
        return sorted(held or []), revisions

    def aliases_each(self, owners: list[str]) -> dict[str, list[str]]:
        """The aliases of each of ``owners``, all of them current names, read in one call."""
        if not owners:
            return {}
        found = self.names_state.get_many("aliases-of", owners, self._legacy_aliases_each)
        return {owner: sorted(held or []) for owner, held in zip(owners, found, strict=True)}

    def _legacy_aliases_each(self, client: Any, owners: list[str]) -> list[list[str]]:
        with client.pipeline(transaction=False) as pipe:
            for owner in owners:
                pipe.smembers(self.key("aliases-of", owner))
            return [sorted(held) for held in pipe.execute()]

    def _legacy_code_of(self, slug):
        return lambda client: client.hget(self.key("code-of"), slug)

    def _legacy_codes(self, code):
        return lambda client: json.loads(client.hget(self.key("codes"), code) or "null")

    def _legacy_seq(self, code: str, client: Any) -> dict[str, int] | None:
        return {kind: int(n) for kind, n in client.hgetall(self.key("seq", code)).items()} or None

    def _legacy_name(self, name):
        return lambda client: row(client.hgetall(self.key("name", name)))

    def _legacy_names(self, client, names):
        rows = []
        for start in range(0, len(names), NAMES_PAGE):
            with client.pipeline(transaction=False) as pipe:
                for name in names[start : start + NAMES_PAGE]:
                    pipe.hgetall(self.key("name", name))
                rows += [row(raw) for raw in pipe.execute()]
        return rows

    def code_of(self, slug):
        return self.names_state.get("code-of", slug, self._legacy_code_of(slug)) or ""

    def swarm(self, code):
        return self.names_state.get("codes", code, self._legacy_codes(code)) or {}

    def _hold_code(self, code, record):
        return self.names_state.amend("codes", code, _unless_held(record), self._legacy_codes(code))

    def _hold_code_of(self, slug, code):
        return self.names_state.amend("code-of", slug, _unless_held(code), self._legacy_code_of(slug))

    def mint_code(self, slug, ledger, repo):
        """The swarm's code, minted and registered the first time; a code another swarm holds is minted again."""
        held = self.code_of(slug)
        if held:
            return held
        for _ in range(MINT_ATTEMPTS):
            code = self.mint()
            record = _record(slug, code, ledger, repo)
            if self._hold_code(code, record) is not record:
                continue
            owner = self._hold_code_of(slug, code)
            if owner == code:
                return code
            self.names_state.restore({state_key("codes", code): None})
            return owner
        raise NamingError(f"no free swarm code after {MINT_ATTEMPTS} tries")

    def adopt(self, slug, code, ledger, repo):
        """Register a code the swarm record already carries, as after a restore into an emptied Redis."""
        self._hold_code(code, _record(slug, code, ledger, repo))
        self._hold_code_of(slug, code)

    def swarm_slug(self, ref):
        """The ledger slug a swarm name `swarm@<code>` stands for while that swarm holds the code; ref otherwise."""
        try:
            code = swarm_code(ref)
            slug = self.swarm(code).get("swarm")
            return slug if slug and self.code_of(slug) == code else ref
        except state.unavailable() as exc:
            logging.getLogger(__name__).warning("swarm alias lookup failed for %s: %s", ref, exc)
            return ref

    def release(self, slug):
        """Forget which code a removed swarm held; the code itself stays taken, so its names stay unique."""
        self.names_state.amend("code-of", slug, lambda _: None, self._legacy_code_of(slug))

    def swarm_keys(self, slug):
        """The swarm's Redis keys written before the names state store, for a snapshot."""
        legacy = self.names_state.legacy
        code = self.code_of(slug)
        if not code or legacy is None:
            return []
        listed = legacy.lrange(self.key("names", code), 0, -1)
        keys = [self.key("seq", code), self.key("names", code)]
        for name in listed:
            keys += [self.key("name", name), self.key("aliases-of", name)]
            keys += [self.key("alias", old) for old in legacy.smembers(self.key("aliases-of", name))]
        return keys

    def export(self, slug: str) -> dict[str, Any]:
        """The swarm's names state, each state key with its value, for a snapshot."""
        code = self.code_of(slug)
        if not code:
            return {}
        rows = {
            state_key("codes", code): self.swarm(code),
            state_key("code-of", slug): code,
            state_key("seq", code): self._seq(code),
        }
        for found in self.names(slug):
            if not found:
                continue
            name = found["name"]
            rows[state_key("name", name)] = {k: v for k, v in found.items() if k != "name"}
            olds = self.aliases(name)
            rows[state_key("aliases-of", name)] = olds
            rows.update({state_key("alias", old): name for old in olds})
        return rows

    def legacy_rows(self, client: Any) -> dict[str, Any]:
        """Every names key written before the names state store, each as the state key and value export gives it, so
        a bus that never reads those keys keeps every swarm's codes, counters, name rows and aliases."""
        rows: dict[str, Any] = {}
        rows.update(
            (state_key("codes", code), json.loads(raw)) for code, raw in client.hgetall(self.key("codes")).items()
        )
        rows.update((state_key("code-of", slug), code) for slug, code in client.hgetall(self.key("code-of")).items())
        rows.update((state_key("seq", code), self._legacy_seq(code, client)) for code in self._parts(client, "seq"))
        held = self._parts(client, "aliases-of")
        rows.update(
            (state_key("aliases-of", name), sorted(client.smembers(self.key("aliases-of", name)))) for name in held
        )
        names = self._parts(client, "name")
        rows.update(zip((state_key("name", name) for name in names), self._legacy_names(client, names)))
        olds = self._parts(client, "alias")
        found = client.mget([self.key("alias", old) for old in olds]) if olds else []
        rows.update(zip((state_key("alias", old) for old in olds), found))
        return {key: value for key, value in rows.items() if value is not None}

    def _parts(self, client: Any, kind: str) -> list[str]:
        head = self.key(kind, "")
        return [key.removeprefix(head) for key in client.scan_iter(match=f"{head}*", count=NAMES_PAGE)]

    def _seq(self, code: str) -> dict[str, int]:
        return self.names_state.get("seq", code, partial(self._legacy_seq, code)) or {}

    def read_ahead(self, slug: str, code: str, lane: str) -> None:
        """Asks together for what ``next`` and the first look at its name read one after another, so inside a joined
        step they are answered from it. Changes nothing, and nothing depends on it."""
        client = self.names_state.legacy
        if client is None or not code:
            return
        held = [state_key("codes", code), state_key("code-of", slug), state_key("seq", code)]
        read_many(self.names_state.shared, held)
        name = build(TYPES[lane], code, self._seq(code).get(TYPES[lane], 0) + 1)
        with client.pipeline(transaction=False) as pipe:
            pipe.hmget(self.names_state.shared.watch_key, [state_key("name", name), state_key("alias", name)])
            pipe.hgetall(self.key("name", name))
            pipe.get(self.key("alias", name))
            pipe.execute()

    def next(self, slug: str, lane: str, at: int = 0) -> str:
        code = self.code_of(slug)
        if not code:
            raise NamingError(f"swarm {slug} has no code yet")
        kind = TYPES[lane]
        counted = self.names_state.amend(
            "seq",
            code,
            lambda seq: {**(seq or {}), kind: (seq or {}).get(kind, 0) + 1},
            partial(self._legacy_seq, code),
        )
        name = build(kind, code, counted[kind])
        record = dict(zip(SPAWN_FIELDS, (kind, counted[kind], code, slug, UNBOUND_SESSION, at, NOT_RETIRED)))
        self.names_state.amend("name", name, lambda _: record, self._legacy_name(name))
        return name

    def entry(self, name):
        name = self.resolve(name)
        found = self.names_state.get("name", name, self._legacy_name(name))
        return {"name": name, **found} if found else {}

    def entries(self, names: list[str]) -> dict[str, dict[str, Any]]:
        """``entry`` of each of ``names``, read together."""
        if not names:
            return {}
        current = self.resolve_many(names)
        rows = self.names_state.get_many("name", list(current.values()), self._legacy_names)
        return {
            name: {"name": held, **found} if found else {}
            for (name, held), found in zip(current.items(), rows, strict=True)
        }

    def note(self, name, **fields):
        name = self.resolve(name)
        self.names_state.amend(
            "name", name, lambda found: KEEP if found is None else {**found, **fields}, self._legacy_name(name)
        )

    def retire(self, name, at):
        row = self.entry(name)
        if row and not row["retired_at"]:
            self.note(name, retired_at=at)

    def minted(self, slug: str) -> list[str]:
        """Every name the swarm was given, read without a name row: the legacy name list, then each number of each
        counter."""
        legacy = self.names_state.legacy
        code = self.code_of(slug)
        if not code:
            return []
        listed = legacy.lrange(self.key("names", code), 0, -1) if legacy is not None else []
        known = set(listed)
        counted = (build(kind, code, n) for kind, top in sorted(self._seq(code).items()) for n in range(1, top + 1))
        return [*listed, *(name for name in counted if name not in known)]

    def names(self, slug):
        """The legacy name list first, then names the counters minted since, in spawn order."""
        legacy = self.names_state.legacy
        code = self.code_of(slug)
        if not code:
            return []
        listed = legacy.lrange(self.key("names", code), 0, -1) if legacy is not None else []
        counted = [build(kind, code, n) for kind, top in self._seq(code).items() for n in range(1, top + 1)]
        known = set(listed)
        every = [*listed, *(name for name in counted if name not in known)]
        if not every:
            return []
        resolved = self.resolve_many(every)
        rows = self.names_state.get_many("name", [resolved[name] for name in every], self._legacy_names)
        found = [{"name": resolved[name], **raw} if raw else {} for name, raw in zip(every, rows)]
        spawned = sorted((raw for raw in found[len(listed) :] if raw), key=lambda raw: raw["spawned_at"])
        return [*found[: len(listed)], *spawned]

    def slug_of(self, name):
        """The swarm an agent name belongs to, '' for anything else."""
        name = self.resolve(name)
        parsed = parse(name)
        if parsed:
            return self.swarm(parsed.code).get("swarm", "")
        return legacy_slug(name)

    def successor(self, name):
        """The agent of the same type that took over in the same swarm: the first one spawned after it that has not
        retired, '' when there is none yet."""
        name = self.resolve(name)
        parsed = parse(name)
        if not parsed or not self.entry(name):
            return ""
        for number in range(parsed.number + 1, self._seq(parsed.code).get(parsed.kind, 0) + 1):
            other = build(parsed.kind, parsed.code, number)
            found = self.entry(other)
            if found.get("type") == parsed.kind and not found.get("retired_at"):
                return other
        return ""


def registered_slug(name):
    """The swarm of a name from the registry, None without one; raises when its alias cannot be read, where slug_of
    would swallow the failure."""
    names = registry()
    if names is None:
        return None
    return names.slug_of(names._alias_of(name) or name)
