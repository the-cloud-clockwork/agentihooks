from pathlib import Path
from unittest.mock import Mock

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
