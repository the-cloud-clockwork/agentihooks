from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable
from weakref import WeakKeyDictionary

import mcp.types as mt
import watchfiles
from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from starlette.requests import Request
from starlette.responses import JSONResponse
from watchfiles import Change, DefaultFilter

from hooks.context import profile_chain
from hooks.doctrine import gate, loader
from hooks.doctrine.index import manifestos
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine, Section
from hooks.mcp import _peer
from hooks.mcp._library import LIBRARY, Document, Home, etag, file_stamp, named_homes, read_skills
from hooks.mcp._session import caller_value
from hooks.proc import start_time
from scripts.profiles import doctrine as store
from scripts.scheduler.process_timer import async_wait as scheduled_wait
from scripts.targets._common import install_module

logger = logging.getLogger(__name__)
STATES: WeakKeyDictionary[FastMCP[Any], Changes] = WeakKeyDictionary()
SESSIONS_KEPT = 1024
GREETINGS = frozenset({"initialize", "server/discover"})
_MEMBERSHIP_RECHECK_SECONDS = 2.0
NOTIFICATIONS = (mt.ResourceListChangedNotification, mt.PromptListChangedNotification, mt.ToolListChangedNotification)


awatch = cast(Callable[..., AsyncGenerator[set[tuple[Change, str]], None]], getattr(watchfiles, "awatch"))


class ChainState(Protocol):
    read_state: Callable[[], dict[str, Any]]
    bundle_path: Callable[[dict[str, Any], Mapping[str, str] | None], Path | None]
    user_bundle_path: Callable[[dict[str, Any], Mapping[str, str] | None], Path | None]
    shared_bundle_path: Callable[[dict[str, Any], Mapping[str, str] | None], Path | None]
    active_profile: Callable[[dict[str, Any]], str | None]
    linked_profiles: Callable[[dict[str, Any]], dict[str, Path]]


async def calling_client() -> str:
    """Who sends the current request, the same for each request of one client though the server keeps no session."""
    pid = await asyncio.to_thread(_peer.caller_pid)
    if pid:
        return f"process:{pid}:{start_time(pid)}"
    return "names:" + "\n".join(caller_value(name) for name in ("AGENTIHOOKS_AGENT_NAME", *store.HOMES, "PWD"))


class Changes(Middleware):
    def __init__(self) -> None:
        self.dirty: dict[Path, int] = {}
        self.seen: OrderedDict[str, dict[Path, int]] = OrderedDict()
        self.watching = asyncio.Event()
        self.watcher: asyncio.Task[None] | None = None
        self.users = 0

    def mark(self, homes: frozenset[Path]) -> None:
        for home in homes:
            self.dirty[home] = self.dirty.get(home, 0) + 1

    def _known(self, client: str, first: dict[Path, int]) -> dict[Path, int]:
        """What the client was told of, first when it is new; the clients asked for longest ago are forgotten."""
        seen = self.seen.setdefault(client, first)
        self.seen.move_to_end(client)
        while len(self.seen) > SESSIONS_KEPT:
            self.seen.popitem(last=False)
        return seen

    def heard(self, client: str, homes: frozenset[Path]) -> None:
        """Note that a client was told of these homes as they stand now, on the stream it listens to."""
        self._known(client, {}).update({home: self.dirty.get(home, 0) for home in homes})

    async def on_request(
        self,
        context: MiddlewareContext[mt.Request[Any, Any]],
        call_next: CallNext[mt.Request[Any, Any], Any],
    ) -> Any:
        ctx = context.fastmcp_context
        greeting = context.method in GREETINGS
        homes = named_homes()
        changed = any(self.dirty.get(home, 0) for home in homes)
        if ctx is not None and (greeting or (changed and ctx.request_context is not None)):
            client = await calling_client()
            current = {home: self.dirty.get(home, 0) for home in homes}
            seen = self._known(client, dict(current) if greeting else {})
            if not greeting and any(generation > seen.get(home, 0) for home, generation in current.items()):
                seen.update(current)
                for notification in NOTIFICATIONS:
                    await ctx.send_notification(notification())
        return await call_next(context)


def changes(mcp: FastMCP[Any]) -> Changes:
    if mcp not in STATES:
        STATES[mcp] = Changes()
    return STATES[mcp]


@runtime_checkable
class Invalidatable(Protocol):
    def invalidate(self) -> None: ...


def invalidate(mcp: FastMCP[Any]) -> None:
    for provider in mcp.providers:
        if isinstance(provider, Invalidatable):
            provider.invalidate()


def source_layers(home: Path | None = None) -> tuple[Path, ...]:
    return tuple(layer.root for layer in _layers(home))


def _bundles(source: ChainState, state: dict[str, Any]) -> tuple[Path | None, Path | None, Path | None]:
    return (
        source.bundle_path(state, os.environ),
        source.user_bundle_path(state, os.environ),
        source.shared_bundle_path(state, os.environ),
    )


def _layers(home: Path | None = None) -> tuple[Layer, ...]:
    source = cast(ChainState, profile_chain)
    state = source.read_state()
    bundle, user, shared = _bundles(source, state)
    chain = profile_chain.rendered_chain(home) if home is not None else []
    names = ",".join(chain) if chain else source.active_profile(state) or "default"
    dirs = profile_chain.rendered_dirs(bundle, names, source.linked_profiles(state), user, shared)
    package = cast(Path, install_module().PACKAGE_FEATURES_DIR)
    roots = list(profile_chain.package_layer(dirs, ("package", package)))
    roots += [
        (name, profile_chain.layer_root(path))
        for name, path in (("bundle", bundle), ("shared bundle", shared), ("user bundle", user))
        if path is not None
    ]
    roots += dirs
    held = {path.resolve(): name for name, path in reversed(roots) if path.is_dir()}
    return tuple(Layer(name, path) for path, name in reversed(held.items()))


def _citation_aliases(index: Doctrine, aliases: Mapping[str, Collection[str]]) -> dict[str, list[str]]:
    declared = manifestos(index.documents)
    owners = {stem: [name for name, file in declared.items() if file == stem] for stem in declared.values()}
    found = {
        alias: list(dict.fromkeys(target for stem in stems for target in owners.get(stem, [stem])))
        for alias, stems in aliases.items()
    }
    for name in declared:
        document = index.documents[name]
        for alias in (name, document.title, document.cite):
            if alias:
                targets = found.setdefault(store.citation_alias(alias), [])
                if name not in targets:
                    targets.append(name)
    return found


def _declared_sections(documents: dict[str, store.Doc], names: Mapping[str, str]) -> None:
    for name, stem in names.items():
        for document in tuple(documents.values()):
            if document.group == stem and "#" in document.id:
                identifier = f"{name}#{document.id.partition('#')[2]}"
                documents.setdefault(identifier, replace(document, id=identifier, group=name))


def _source_documents(
    layers: tuple[Layer, ...], index: Doctrine
) -> tuple[dict[str, store.Doc], dict[str, Section], dict[str, list[str]]]:
    catalogue = gate.catalogue(layers)
    documents = dict(catalogue.docs)
    sections: dict[str, Section] = {}
    for key, document in index.documents.items():
        if document.path is not None:
            documents[key] = store.Doc(key, key, document.title, document.path.read_text(), roles=document.roles)
    _declared_sections(documents, manifestos(index.documents))
    for key, section in {**index.sections, **index.rules}.items():
        if section.text:
            identifier, text = key, section.text
        else:
            found = gate.source(key, section, index, catalogue)
            identifier, text = found.id, found.text
        owners = sorted((name for name in index.documents if key.startswith(f"{name}.")), key=len)
        owner = section.document or next(reversed(owners), "")
        if owner and key.startswith(f"{owner}."):
            identifier = f"{owner}#{key.removeprefix(owner + '.')}"
        group = identifier.partition("#")[0]
        old = documents.get(identifier)
        roles = section.roles if section.roles is not None else old.roles if old else ()
        documents[identifier] = store.Doc(
            identifier,
            group,
            section.title or section.heading or store.describe(text),
            text,
            skill=old.skill if old else None,
            roles=roles,
        )
        sections[identifier] = section
    return documents, sections, _citation_aliases(index, catalogue.aliases)


def _layer_gone(rendered: Mapping[str, Any]) -> bool:
    source = cast(ChainState, profile_chain)
    state = source.read_state()
    bundle, user, shared = _bundles(source, state)
    for slot, path in (("bundle", bundle), ("shared_bundle", shared), ("user_bundle", user)):
        recorded = cast(dict[str, str], state.get(slot) or {})
        if path is None and (rendered.get(f"{slot}_commit") or recorded.get("path")):
            return True
    chain = cast(list[str], rendered.get("chain") or [])
    try:
        dirs = profile_chain.rendered_dirs(bundle, ",".join(chain), source.linked_profiles(state), user, shared)
    except ValueError:
        return True
    return not set(chain) <= {name for name, _ in dirs}


def source_home(home: Home) -> Home:
    stamp = (
        cast(dict[str, Any], json.loads((home.root / profile_chain.RENDER_STAMP).read_text()))
        if (home.root / profile_chain.RENDER_STAMP).is_file()
        else {}
    )
    rendered = stamp.get("render", stamp)
    if "profiles" not in rendered or _layer_gone(rendered):
        return home
    layers = _layers(home.root)
    index = loader.load(layers)
    docs, sections, aliases = _source_documents(layers, index)
    documents: dict[str, Document] = {}
    for key, doc in docs.items():
        section = sections.get(key)
        prior = home.documents.get(key)
        place = (
            {"request": "demand", "always": "start"}.get(section.level, section.level)
            if section
            else (prior.place if prior else "demand")
        )
        documents[key] = Document(
            key,
            doc.group,
            doc.description,
            place,
            etag(doc.text),
            len(doc.text),
            section.digest if section else "",
            section.triggers if section else (),
            doc.roles,
            section.paths if section else (),
            section.content if section else (),
        )
    paths = (
        "doctrine.yaml",
        "manifestos",
        "templates",
        ".claude/skills",
        "skills",
        "rules",
        ".claude/rules",
        "CLAUDE.md",
        ".claude/CLAUDE.md",
    )
    watched = (*home.watched, *(layer.root / name for layer in layers for name in paths))
    assets = {f"{key}/{name}": file for key, section in sections.items() for name, file in section.assets.items()}
    return replace(
        home,
        documents=documents,
        skills=dict(
            read_skills(
                {
                    doc.skill.name: doc.skill
                    for doc in docs.values()
                    if doc.skill is not None and doc.skill.name in home.skills
                }
            )
        ),
        instructions=index.instructions or home.instructions,
        assets=assets,
        watched=watched,
        files=file_stamp(watched),
        source_texts={key: doc.text for key, doc in docs.items()},
        source_aliases=aliases,
    )


def _inputs(change: Change, file: str) -> bool:
    if not DefaultFilter()(change, file):
        return False
    parts = Path(file).parts
    return (
        parts[-1] in ("doctrine.yaml", ".claude")
        or "manifestos" in parts
        or "templates" in parts
        or "rules" in parts
        or "skills" in parts
        or any(
            parts[position] == ".claude" and parts[position + 1] in ("skills", "rules")
            for position in range(len(parts) - 1)
        )
    )


def _belongs(file: str, layer: Path) -> bool:
    path = Path(file)
    if not path.is_relative_to(layer):
        return False
    parts = path.relative_to(layer).parts
    return bool(parts) and (
        parts == ("doctrine.yaml",)
        or parts[0] in ("manifestos", "templates", "skills", "rules")
        or (len(parts) > 1 and parts[0] == ".claude" and parts[1] in ("skills", "rules"))
        or parts == (".claude",)
    )


def _memberships() -> dict[Path, tuple[Path, ...]]:
    return {home: source_layers(home) for home in LIBRARY.roots()}


def _watch_paths(members: dict[Path, tuple[Path, ...]]) -> tuple[Path, ...]:
    layers = tuple(dict.fromkeys((*source_layers(), *(root for roots in members.values() for root in roots))))
    paths = tuple(
        dict.fromkeys(
            path
            for layer in layers
            for name in (
                "doctrine.yaml",
                "manifestos",
                "templates",
                "skills",
                "rules",
                ".claude/skills",
                ".claude/rules",
            )
            if (path := layer / name).exists()
        )
    )
    return tuple(path for path in paths if not any(path != parent and path.is_relative_to(parent) for parent in paths))


async def _source_changes(roots: tuple[Path, ...]) -> AsyncGenerator[set[tuple[Change, str]]]:
    if roots:
        async for batch in awatch(
            *roots,
            watch_filter=_inputs,
            debounce=100,
            poll_delay_ms=5000,
            rust_timeout=2000,
            yield_on_timeout=True,
        ):
            yield batch
    else:
        while True:
            await scheduled_wait(_MEMBERSHIP_RECHECK_SECONDS)
            yield set()


async def _watch_sources(mcp: FastMCP[Any]) -> None:
    from scripts.mcp_serving.watch import tell_changed

    state = changes(mcp)
    while True:
        try:
            await asyncio.to_thread(loader.load, _layers())
            members = _memberships()
            roots = _watch_paths(members)
            checked = time.monotonic()
            async for batch in _source_changes(roots):
                state.watching.set()
                if not batch and time.monotonic() - checked < _MEMBERSHIP_RECHECK_SECONDS:
                    continue
                current = _memberships()
                current_roots = _watch_paths(current)
                batch |= {(Change.modified, str(path)) for path in set(roots) ^ set(current_roots)}
                if batch:
                    affected = frozenset(
                        home
                        for home in members.keys() | current.keys()
                        if any(
                            _belongs(file, layer)
                            for _, file in batch
                            for layer in (*members.get(home, ()), *current.get(home, ()))
                        )
                    )
                    changed = await asyncio.to_thread(LIBRARY.refresh, affected)
                    invalidate(mcp)
                    if changed:
                        await tell_changed(mcp, changed)
                checked = time.monotonic()
                members = current
                if current_roots != roots:
                    break
        except Exception:
            logger.exception("the reload of the source layers failed")
            await scheduled_wait(1)


@asynccontextmanager
async def source_lifespan(mcp: FastMCP[Any]) -> AsyncGenerator[None]:
    state = changes(mcp)
    state.users += 1
    if state.watcher is None:
        state.watching.clear()
        state.watcher = asyncio.create_task(_watch_sources(mcp))
    try:
        yield
    finally:
        state.users -= 1
        if state.users == 0:
            state.watcher.cancel()
            with suppress(asyncio.CancelledError):
                await state.watcher
            state.watcher = None


async def reload(mcp: FastMCP[Any]) -> bool:
    from scripts.mcp_serving.watch import refresh, tell_changed

    invalidate(mcp)
    changed = await refresh(mcp)
    if not changed:
        await tell_changed(mcp, LIBRARY.roots())
    return changed


def register(mcp: FastMCP[Any]) -> None:
    mcp.add_middleware(changes(mcp))

    async def reload_route(_request: Request) -> JSONResponse:
        return JSONResponse({"changed": await reload(mcp)})

    mcp.custom_route("/reload", methods=["POST"])(reload_route)
