from typing import Any


def open_write(store: Any, slug: str, text: str) -> None:
    # ruleid: feature-culture-write-authority
    store.culture.set(slug, text)
    # ruleid: feature-culture-write-authority
    store.culture.add(slug, text)
    # ruleid: feature-culture-write-authority
    store.culture.add(slug, text, [])


def spelled_out_write(store: Any, slug: str, text: str) -> None:
    # ruleid: feature-culture-write-authority
    store.culture.set(slug, text, by="operator")
    # ruleid: feature-culture-write-authority
    store.culture.add(slug, text, by="")
    # ruleid: feature-culture-write-authority
    store.culture.add(slug, text, [], by="operator")


def held_write(store: Any, slug: str, text: str, by: str) -> None:
    # ok: feature-culture-write-authority
    store.culture.set(slug, text, by=by)
    # ok: feature-culture-write-authority
    store.culture.add(slug, text, by=by)
    # ok: feature-culture-write-authority
    store.culture.add(slug, text, [], by=by)


def held_context_write(ctx: Any, text: str) -> None:
    # ok: feature-culture-write-authority
    ctx.store.culture.set(ctx.watched, text, by=ctx.by)


def read(store: Any, slug: str) -> str:
    # ok: feature-culture-write-authority
    return store.culture.get(slug)
