import tarfile
import threading
import urllib.error
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.stream_keeper import files


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    stream = tmp_path / "store" / "jetstream" / "ACME" / "streams" / "KV_kept"
    (stream / "msgs").mkdir(parents=True)
    (stream / "meta.inf").write_text('{"name":"KV_kept"}')
    (stream / "msgs" / "1.blk").write_bytes(b"\x00records\xff" * 1000)
    (tmp_path / "store" / "secret").write_text("not a stream")
    held = files.server(tmp_path / "store", "127.0.0.1", 0, "the token")
    threading.Thread(target=held.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{held.server_address[1]}"
    finally:
        held.shutdown()
        held.server_close()


def test_the_folder_of_a_stream_is_fetched_whole_as_a_store_of_its_own(served: str, tmp_path: Path) -> None:
    target = files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "copy")

    assert target == tmp_path / "copy" / "jetstream" / "ACME" / "streams" / "KV_kept"
    assert (target / "meta.inf").read_text() == '{"name":"KV_kept"}'
    assert (target / "msgs" / "1.blk").read_bytes() == b"\x00records\xff" * 1000


@pytest.mark.parametrize(("most_files", "most_bytes"), [(3, 1 << 20), (100, 8999)])
def test_a_copy_with_more_files_or_bytes_than_a_stream_may_hold_is_refused_before_the_rest_is_written(
    served: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, most_files: int, most_bytes: int
) -> None:
    monkeypatch.setattr(files, "MOST_FILES", most_files)
    monkeypatch.setattr(files, "MOST_BYTES", most_bytes)

    with pytest.raises(files.TooMuch) as refused:
        files.fetch(served, "the token", "ACME", "KV_kept", tmp_path / "copy")

    assert isinstance(refused.value, tarfile.TarError)
    assert not list((tmp_path / "copy").rglob("1.blk"))


@pytest.mark.parametrize(
    ("token", "account", "stream", "status"),
    [
        ("another token", "ACME", "KV_kept", 401),
        ("the token", "ACME", "KV_gone", 404),
        ("the token", "..", "secret", 404),
        ("the token", "ACME", "../../../secret", 404),
        ("the token", "ACME/streams", "KV_kept", 404),
    ],
)
def test_a_request_without_the_token_or_with_a_path_for_a_name_gets_nothing(
    served: str, tmp_path: Path, token: str, account: str, stream: str, status: int
) -> None:
    with pytest.raises(urllib.error.HTTPError) as refused:
        files.fetch(served, token, account, stream, tmp_path / "copy")

    assert refused.value.code == status


def test_only_plain_names_of_streams_that_are_there_have_a_folder(tmp_path: Path) -> None:
    (tmp_path / "jetstream" / "$G" / "streams" / "KV_swarm-records").mkdir(parents=True)

    assert (
        files.folder(tmp_path, "$G", "KV_swarm-records")
        == tmp_path / "jetstream" / "$G" / "streams" / "KV_swarm-records"
    )
    assert [
        files.folder(tmp_path, account, stream)
        for account, stream in (("$G", ""), ("", "KV_x"), ("$G", "a/b"), (".", "x"))
    ] == [None] * 4
