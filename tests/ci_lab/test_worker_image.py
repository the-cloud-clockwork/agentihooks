"""The wanted worker image follows the file the environment names at each read, and keeps the last good value."""

import logging
from pathlib import Path

import pytest

from scripts.ci_lab import digests, worker_image

FIRST = "ghcr.io/lab-worker@sha256:first"
SECOND = "ghcr.io/lab-worker@sha256:second"


def _reader(file: Path) -> worker_image.WorkerImage:
    return worker_image.WorkerImage({"CI_LAB_IMAGE_FILE": str(file), "CI_LAB_IMAGE": "ghcr.io/lab-worker@sha256:set"})


@pytest.mark.feature("lab-worker-image-read-live")
def test_a_rewritten_file_changes_the_next_read(tmp_path: Path) -> None:
    file = tmp_path / "image"
    file.write_text(f"{FIRST}\n")
    read = _reader(file)
    assert read() == FIRST
    file.write_text(f"  {SECOND}\n")
    assert read() == SECOND


@pytest.mark.feature("lab-worker-image-read-live")
def test_a_removed_an_empty_or_an_undecodable_file_keeps_the_last_value(tmp_path: Path) -> None:
    file = tmp_path / "image"
    file.write_text(FIRST)
    read = _reader(file)
    assert read() == FIRST
    file.write_text(" \n")
    assert read() == FIRST
    file.write_bytes(b"\xff\xfe")
    assert read() == FIRST
    file.unlink()
    assert read() == FIRST
    file.write_text(SECOND)
    assert read() == SECOND


@pytest.mark.feature("lab-worker-image-read-live")
def test_a_file_never_read_falls_back_to_the_setting_then_to_empty(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    assert _reader(missing)() == "ghcr.io/lab-worker@sha256:set"
    assert worker_image.WorkerImage({"CI_LAB_IMAGE_FILE": str(missing)})() == ""


@pytest.mark.parametrize("environ", [{}, {"CI_LAB_IMAGE_FILE": ""}])
@pytest.mark.feature("lab-worker-image-read-live")
def test_no_file_setting_answers_the_image_setting_unchanged(environ: dict[str, str]) -> None:
    assert worker_image.WorkerImage({**environ, "CI_LAB_IMAGE": " image\n"})() == " image\n"
    assert worker_image.WorkerImage(environ)() == ""


@pytest.mark.feature("lab-worker-image-read-live")
def test_each_loss_of_the_file_is_logged_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    file = tmp_path / "image"
    file.write_text(FIRST)
    read = _reader(file)

    def logged() -> list[str]:
        return [record.getMessage() for record in caplog.records if record.name == worker_image.__name__]

    with caplog.at_level(logging.WARNING, logger="scripts.ci_lab.worker_image"):
        assert read() == FIRST
        assert logged() == []
        file.unlink()
        assert [read(), read()] == [FIRST, FIRST]
        assert logged() == [f"no worker image in {file}; keeping {FIRST}"]
        file.write_text(SECOND)
        assert read() == SECOND
        file.write_text("")
        assert [read(), read()] == [SECOND, SECOND]
    assert logged()[1:] == [f"no worker image in {file}; keeping {SECOND}"]


@pytest.mark.feature("test-install-inputs-cache-keys")
@pytest.mark.parametrize("path", [".github/test-excludes.txt", ".github/test-constraints.txt"])
def test_a_heads_test_excludes_or_constraints_change_rekeys_its_static_and_test_units(path: str) -> None:
    chain = digests.Toolchain("3.12", {}, "", "", "", {})
    heads = [worker_image.keyed(chain, FIRST, files) for files in ({}, {path: "old"}, {path: "new"})]
    static = {digests.static_key(digests.StaticInputs("gate", {}, {}, "grader", head)) for head in heads}
    tests = {digests.test_key(digests.TestInputs({}, {}, (), head)) for head in heads}
    assert (len(static), len(tests)) == (3, 3)
