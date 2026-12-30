"""A first load of the ledger page asks for every script module at once, not one round of imports after another."""

import re

import pytest

from scripts.swarm_ledger import ledger_server, page_assets

pytestmark = pytest.mark.unit

VERSION = "0123456789ab"
IMPORT = re.compile(r"""(?:import|export)\s[^;]*?from\s*["'](\./[^"']+)["']|import\s*["'](\./[^"']+)["']""")
LINK = re.compile(r'<link rel="modulepreload" href="/static/([0-9a-f]{12})/(js/[a-z_]+\.js)">')


def reached(entry: str = "main.js") -> set[str]:
    """Every module the entry script loads by a static import, itself included."""
    found: set[str] = set()
    left = [entry]
    while left:
        name = left.pop()
        if name in found:
            continue
        found.add(name)
        text = (page_assets.MODULES / name).read_text(encoding="utf-8")
        left += [(one or other).removeprefix("./") for one, other in IMPORT.findall(text)]
    return found


def shell() -> str:
    return page_assets.preloaded(page_assets.SHELL.read_text(encoding="utf-8"), VERSION)


@pytest.mark.feature("ledger-page-preloads-modules")
def test_the_page_names_every_module_its_entry_script_reaches_and_no_other() -> None:
    links = LINK.findall(shell())
    assert {version for version, _ in links} == {VERSION}
    assert sorted(name for _, name in links) == sorted(f"js/{name}" for name in reached())
    assert len(links) > 30


@pytest.mark.feature("ledger-page-preloads-modules")
def test_the_module_links_stand_in_the_head_before_the_first_script() -> None:
    page = shell()
    assert len(LINK.findall(page[: page.index("</head>")])) == len(LINK.findall(page))
    assert page.rindex("modulepreload") < page.index("<script")


@pytest.mark.feature("ledger-page-preloads-modules")
def test_every_module_link_is_a_file_the_server_serves() -> None:
    assets = page_assets.static_assets()
    for version, name in LINK.findall(shell()):
        assert assets[name].is_file()
        assert ledger_server.STATIC_RE.fullmatch(f"/static/{version}/{name}")


@pytest.mark.feature("ledger-page-preloads-modules")
def test_the_served_ledger_page_carries_the_module_links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_server.repository, "read", lambda slug, part: {"title": "Shown"})
    monkeypatch.setattr(ledger_server, "served_version", lambda: VERSION)
    page = ledger_server.page_for("demo-2026-01-01")
    assert "<title>Shown</title>" in page
    assert sorted(name for _, name in LINK.findall(page)) == sorted(f"js/{name}" for name in reached())
