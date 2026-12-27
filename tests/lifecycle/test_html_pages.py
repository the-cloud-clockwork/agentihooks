import io
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from scripts.lifecycle import html_pages, html_server, html_service
from tests.joined_server import joined

pytestmark = pytest.mark.feature("durable-html-pages")


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HTML_HOME", str(tmp_path / "permanent"))
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/report.git"], check=True
    )
    return repo


@pytest.mark.feature("durable-html-pages")
def test_bookmark_survives_source_removal_and_server_restart(repository: Path, tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    page = scratch / "index.html"
    page.write_text('<title>Report</title><link rel="stylesheet" href="style.css"><p>Kept</p>')
    (scratch / "style.css").write_text("p { color: blue; }")
    saved = html_pages.save(page, repository, seat="eng-2@sample")
    shutil.rmtree(scratch)
    for _ in range(2):
        server = joined(html_server.make_server(port=0))
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            address = base + saved["url"].split(":8767", 1)[1]
            with urlopen(address) as response:
                assert b"<p>Kept</p>" in response.read()
            with urlopen(address.rsplit("/", 1)[0] + "/style.css") as response:
                assert b"color: blue" in response.read()
            with urlopen(base) as response:
                assert saved["url"].encode() in response.read()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
    assert saved["url"].startswith("http://127.0.0.1:8767/pages/")


@pytest.mark.feature("durable-html-pages")
def test_fresh_agent_finds_repository_and_seat_learning(repository: Path, tmp_path: Path) -> None:
    page = tmp_path / "index.html"
    page.write_text("<title>Capacity review</title><p>Room</p>")
    saved = html_pages.save(page, repository, seat="eng-2@sample")
    found = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.lifecycle.html_pages",
            "list",
            "--repository",
            str(repository),
            "--seat",
            "eng-2@sample",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=dict(os.environ),
    )
    assert json.loads(found.stdout) == [saved]
    journal = next((repository / "learnings").rglob("learnings.md")).read_text()
    assert all(value in journal for value in ("Capacity review", saved["date"], saved["url"]))
    seat_notes = html_pages.seat_learnings("eng-2@sample").read_text()
    assert all(value in seat_notes for value in ("Capacity review", saved["date"], saved["url"]))


@pytest.mark.feature("durable-html-pages")
@pytest.mark.parametrize("local_copy", [False, True])
def test_render_cli_keeps_pages_with_or_without_an_output_path(
    repository: Path, tmp_path: Path, local_copy: bool
) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "title": "Saved by renderer",
                "conclusion": "Stored",
                "panels": [{"type": "stat", "title": "Total", "value": 4}],
            }
        )
    )
    script = Path(__file__).resolve().parents[2] / "profiles/package/skills/create-html-artifact/scripts/render.py"
    command = [sys.executable, str(script), "--spec", str(spec), "--repository", str(repository), "--save-only"]
    if local_copy:
        command.extend(["--output", str(tmp_path / "copy/index.html")])
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    saved = json.loads(result.stdout)
    assert Path(saved["file"]).is_relative_to(html_pages.root())
    assert "Saved by renderer" in Path(saved["file"]).read_text()
    assert saved["url"] == html_pages.list_pages(repository)[0]["url"]
    assert (tmp_path / "copy/index.html").exists() is local_copy


@pytest.mark.feature("durable-html-pages")
def test_render_keeps_the_page_and_succeeds_where_no_service_manager_runs(repository: Path, tmp_path: Path) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "title": "Saved on a hive",
                "conclusion": "Stored",
                "panels": [{"type": "stat", "title": "Total", "value": 4}],
            }
        )
    )
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "git").symlink_to(str(shutil.which("git")))
    script = Path(__file__).resolve().parents[2] / "profiles/package/skills/create-html-artifact/scripts/render.py"
    command = [sys.executable, str(script), "--spec", str(spec), "--repository", str(repository)]
    result = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "PATH": str(tools)})
    assert result.returncode == 0, result.stderr
    saved = json.loads(result.stdout)
    assert saved["url"] == html_pages.list_pages(repository)[0]["url"]
    assert saved["scope"] == "saved on this machine, which runs no page service"


@pytest.mark.feature("durable-html-pages")
def test_concurrent_pages_keep_distinct_addresses_and_repository_groups(repository: Path, tmp_path: Path) -> None:
    page = tmp_path / "index.html"
    page.write_text("<title>Same title</title><p>Report</p>")
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(lambda _: html_pages.save(page, repository), range(2)))
    assert saved[0]["url"] != saved[1]["url"]
    assert len(html_pages.list_pages(repository=repository)) == 2
    second = tmp_path / "other"
    second.mkdir()
    subprocess.run(["git", "init", "-q", str(second)], check=True)
    subprocess.run(
        ["git", "-C", str(second), "remote", "add", "origin", "git@github.com:another/report.git"], check=True
    )
    html_pages.save(page, second)
    assert len(html_pages.list_pages(repository=repository)) == 2
    assert len(html_pages.list_pages(repository=second)) == 1


@pytest.mark.feature("durable-html-pages")
def test_import_is_idempotent_and_preserves_unmarked_pages(repository: Path, tmp_path: Path) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "guide.html").write_text("<title>Old guide</title><p>Found</p>")
    first = html_pages.import_pages(legacy, repository)
    second = html_pages.import_pages(legacy, repository)
    assert len(first) == 1
    assert second == first
    assert len(html_pages.list_pages()) == 1


@pytest.mark.feature("durable-html-pages")
def test_asset_only_change_preserves_both_imported_versions(repository: Path, tmp_path: Path) -> None:
    legacy = tmp_path / "legacy-assets"
    legacy.mkdir()
    (legacy / "index.html").write_text('<title>Report</title><link rel="stylesheet" href="style.css">')
    style = legacy / "style.css"
    style.write_text("body { color: blue; }")
    before = html_pages.import_pages(legacy, repository)[0]
    style.write_text("body { color: pink; }")
    after = html_pages.import_pages(legacy, repository)[0]
    assert before["url"] != after["url"]
    assert (Path(before["file"]).parent / "style.css").read_text() == "body { color: blue; }"
    assert (Path(after["file"]).parent / "style.css").read_text() == "body { color: pink; }"
    assert html_pages.import_pages(legacy, repository) == [after]
    assert len(html_pages.list_pages(repository)) == 2


@pytest.mark.feature("durable-html-pages")
def test_server_refuses_traversal_and_escaping_symlinks(repository: Path, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    page = source / "index.html"
    page.write_text("<title>Safe</title>")
    (source / "escape.css").symlink_to(tmp_path / "outside.css")
    with pytest.raises(ValueError, match="symlink"):
        html_pages.save(page, repository)
    (source / "escape.css").unlink()
    html_pages.save(page, repository)
    server = joined(html_server.make_server(port=0))
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        with pytest.raises(HTTPError) as error:
            urlopen(f"http://127.0.0.1:{server.server_port}/pages/%2e%2e/%2e%2e/catalog")
        assert error.value.code == 404
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.feature("durable-html-pages")
def test_plain_install_registers_a_fixed_port_boot_service(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(html_service.subprocess, "run", run)
    working_root = repository / "with spaces% literal"
    working_root.mkdir()
    result = html_service.install(sys.executable, str(working_root), home=tmp_path)
    unit = tmp_path / ".config/systemd/user/agentihooks-html-pages.service"
    text = unit.read_text()
    assert f"\nWorkingDirectory={repository}/with spaces%% literal\n" in text
    assert "WantedBy=default.target" in text
    assert "Restart=on-failure" in text
    assert "scripts.lifecycle.html_server" in text
    assert "8767" in text
    assert str(repository) in text
    assert any("enable" in command and "--now" in command for command in calls)
    assert "8767" in result


@pytest.mark.feature("durable-html-pages")
def test_service_refuses_another_listener_on_its_fixed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(html_service.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0))
    monkeypatch.setattr(html_service, "urlopen", lambda *args, **kwargs: io.BytesIO(b"a different service"))
    with pytest.raises(RuntimeError, match="belongs to another service"):
        html_service.ensure_running()
