import json
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.lifecycle import artifact_library as library

pytestmark = pytest.mark.feature("durable-html-pages")


@pytest.mark.feature("durable-html-pages")
def test_missing_configuration_keeps_the_local_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTON_ARTIFACTS_INTERNAL_URL", raising=False)
    monkeypatch.delenv("ANTON_ARTIFACTS_SSH_KEY", raising=False)
    publish = Mock()
    monkeypatch.setattr(library, "publish", publish)
    page = {"url": "http://127.0.0.1:8767/pages/local"}
    assert library.save_remote(page) is page
    publish.assert_not_called()


@pytest.mark.feature("durable-html-pages")
def test_search_uses_ranked_sections_and_returns_current_files(monkeypatch: pytest.MonkeyPatch) -> None:
    matches = {"mode": "semantic", "truncated": False, "items": [{"slug": "b"}, {"slug": "removed"}, {"slug": "a"}]}
    items = [{"kind": "file", "slug": "a"}, {"kind": "file", "slug": "b", "url": "https://example.org/a/b"}]
    fetch = Mock(side_effect=[json.dumps(matches).encode(), json.dumps(items).encode()])
    monkeypatch.setattr(library, "request", fetch)
    filters = {"start": "2026-12-01", "metadata": {"repository": "studio"}}
    assert json.loads(library.search("knobs", filters)) == [items[1], items[0]]
    first, second = fetch.call_args_list
    assert first.args[:2] == ("POST", "/search")
    assert json.loads(first.args[2]) == {"query": "knobs", "filters": filters}
    assert second.args == ("GET", "/items")


@pytest.mark.feature("durable-html-pages")
def test_rerender_keeps_the_same_source_and_targets_updates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = tmp_path / "index.html"
    page.write_text("<h1>Preview</h1>")
    request = Mock(return_value=b"{}")
    monkeypatch.setattr(library, "request", request)

    def send(identifier: str, title: str, repo: str) -> dict[str, list[str]]:
        library.publish(
            {
                "id": identifier,
                "file": str(page),
                "source": f"/.render-{identifier}/index.html",
                "title": title,
                "repository": repo,
                "seat": "",
                "date": "2027-01-01T10:00:00Z",
                "update_slug": "original",
            }
        )
        return parse_qs(urlsplit(request.call_args.args[1]).query)

    first = send("one", "OBS cheat sheet", "studio")
    second = send("two", "obs  CHEAT sheet", "studio")
    assert first["source"] == second["source"]
    assert second["legacy_source"] == ["page-two"]
    assert second["slug"] == ["original"]
    assert send("three", "OBS cheat sheet", "different")["source"] != first["source"]


@pytest.mark.feature("durable-html-pages")
def test_browser_domain_is_never_an_agent_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTON_ARTIFACTS_INTERNAL_URL", "https://artifacts.homeofanton.com")
    with pytest.raises(ValueError):
        library.connection()


@pytest.mark.feature("durable-html-pages")
def test_page_export_keeps_relative_assets_private_to_its_folder(tmp_path: Path) -> None:
    root = tmp_path / "page"
    root.mkdir()
    (tmp_path / "outside.png").write_bytes(b"outside")
    (root / "unrelated.png").write_bytes(b"private")
    (root / "cover.png").write_bytes(b"artwork")
    (root / "layout.css").write_text("body{background:url(cover.png)}")
    page = root / "index.html"
    page.write_text('<link href="layout.css"><img src="cover.png"><img src="../outside.png">')
    body = library.inline_assets(page)
    assert b"data:text/css;base64," in body
    assert b"data:image/png;base64,YXJ0d29yaw==" in body
    assert b"b3V0c2lkZQ==" not in body and b"cHJpdmF0ZQ==" not in body


@pytest.mark.feature("durable-html-pages")
def test_transport_failure_returns_the_retained_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library, "configured", lambda: True)
    monkeypatch.setattr(library, "publish", Mock(side_effect=OSError))
    page = {"url": "http://127.0.0.1:8767/pages/local"}
    assert library.save_remote(page) is page


@pytest.fixture
def private(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setenv("ANTON_ARTIFACTS_INTERNAL_URL", library.INTERNAL)
    monkeypatch.setenv("ANTON_ARTIFACTS_SSH_KEY", "unused")
    monkeypatch.delenv("AGENTIHOOKS_ARTIFACTS_ADDRESS", raising=False)
    opened = Mock()
    monkeypatch.setattr(library.socket, "create_connection", opened)
    return opened


@pytest.mark.feature("durable-html-pages")
def test_the_private_address_comes_from_its_setting(private: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ARTIFACTS_ADDRESS", "192.0.2.10")
    context = Mock()
    monkeypatch.setattr(library.ssl, "create_default_context", lambda: context)
    library.connection().connect()
    private.assert_called_once_with(("192.0.2.10", 443), timeout=60)
    context.wrap_socket.assert_called_once_with(
        private.return_value, server_hostname=library.urlsplit(library.INTERNAL).hostname
    )


@pytest.mark.feature("durable-html-pages")
def test_a_missing_address_ends_the_command_with_its_setting(
    private: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["artifact_library", "--search", "cover"])
    with pytest.raises(SystemExit) as ended:
        library.main()
    assert ended.value.code == 2
    assert (
        capsys.readouterr().err == "Set AGENTIHOOKS_ARTIFACTS_ADDRESS to the network address of the artifact library.\n"
    )
    private.assert_not_called()


@pytest.mark.feature("durable-html-pages")
def test_a_missing_address_keeps_the_local_page(private: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library, "publish", lambda page: library.connection().connect())
    page = {"url": "http://127.0.0.1:8767/pages/local"}
    assert library.save_remote(page) is page
    private.assert_not_called()


@pytest.mark.feature("durable-html-pages")
@pytest.mark.parametrize(("origin", "port"), [("http://127.0.0.1:80", 80), ("http://127.0.0.1:65535/", 65535)])
def test_only_the_loopback_tunnel_is_reached_without_a_certificate(
    monkeypatch: pytest.MonkeyPatch, origin: str, port: int
) -> None:
    monkeypatch.setenv("ANTON_ARTIFACTS_INTERNAL_URL", origin)
    client = library.connection()
    assert type(client) is library.http.client.HTTPConnection
    assert (client.host, client.port) == ("127.0.0.1", port)


@pytest.mark.feature("durable-html-pages")
@pytest.mark.parametrize(
    "origin",
    [
        "https://127.0.0.1:8443",
        "HTTP://127.0.0.1:8443",
        "http://127.0.0.1",
        "http://127.0.0.1:8",
        "http://127.0.0.1:844300",
        "http://127.0.0.1:8443/files",
        "http://127.0.0.1:8443?",
        "http://127.0.0.1:8443#",
        "http://127.0.0.1:8443\n",
        " http://127.0.0.1:8443",
        "http://user@127.0.0.1:8443",
        "http://localhost:8443",
        "http://127.0.0.2:8443",
    ],
)
def test_every_other_origin_is_refused(monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
    monkeypatch.setenv("ANTON_ARTIFACTS_INTERNAL_URL", origin)
    with pytest.raises(ValueError):
        library.connection()
