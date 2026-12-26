"""The fresh session check of the release tag fails once one image is left on an older release."""

import io
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import Message
from typing import Any

import pytest

from scripts.feature_checks import release_tag_newest
from scripts.swarm import fresh_proof, lab_start_check

pytestmark = pytest.mark.unit
CHECK = "release-tag-newest"
NEWEST = "sha256:" + "a" * 64
OLDER = "sha256:" + "b" * 64
RELEASE = "https://github.com/the-cloud-clockwork/agentihooks/releases/tag/v2.17.1584"


class Answer(io.BytesIO):
    def __init__(self, address: str, digest: str = "") -> None:
        super().__init__()
        self.address, self.headers = address, Message()
        self.headers["Docker-Content-Digest"] = digest

    def geturl(self) -> str:
        return self.address


def public(behind: str = "", missing: str = "", latest: str = RELEASE) -> Callable[..., Answer]:
    """GitHub and the registry, with the release tag of ``behind`` on an older image and no version of ``missing``."""

    def opened(request: urllib.request.Request, timeout: float = 0) -> Answer:
        url = request.full_url
        if url == release_tag_newest.LATEST:
            return Answer(latest)
        image, _, tag = url.removeprefix("https://ghcr.io/v2/the-cloud-clockwork/").partition("/manifests/")
        assert tag in {"2.17.1584", "release"}
        if image == missing and tag != "release":
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        return Answer(url, OLDER if image == behind and tag == "release" else NEWEST)

    return opened


@pytest.mark.feature("release-tag-newest-fresh-check")
@pytest.mark.parametrize(
    "behind",
    ["", "agentihooks-ci-lab-worker", "agentihooks-worker", "agentihooks-swarm", "agentihooks-hive-worker"],
)
def test_the_check_passes_only_while_every_release_tag_holds_the_newest_release(
    monkeypatch: pytest.MonkeyPatch, behind: str
) -> None:
    monkeypatch.setattr(release_tag_newest, "opened", public(behind))
    assert fresh_proof.CHECKS[CHECK]() is (behind == "")


@pytest.mark.feature("release-tag-newest-fresh-check")
@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"missing": "agentihooks-swarm"}, "the registry answered 404 for .*agentihooks-swarm:2.17.1584"),
        ({"latest": release_tag_newest.LATEST}, "names no stable latest release"),
    ],
    ids=["image-not-pushed-yet", "no-latest-release"],
)
def test_an_answer_that_names_no_digest_or_release_is_not_read(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, str], reason: str
) -> None:
    monkeypatch.setattr(release_tag_newest, "opened", public(**answers))
    with pytest.raises(lab_start_check.CannotTell, match=f"not read, .*{reason}"):
        fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("release-tag-newest-fresh-check")
@pytest.mark.parametrize("silent", ["github.com", "ghcr.io"])
def test_a_host_that_cannot_be_reached_is_not_read_and_never_waited_for_long(
    monkeypatch: pytest.MonkeyPatch, silent: str
) -> None:
    waited: list[float] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> Any:
        waited.append(timeout)
        if request.host == silent:
            raise urllib.error.URLError("no route")
        return public()(request)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(lab_start_check.CannotTell, match="not read, "):
        fresh_proof.CHECKS[CHECK]()
    assert set(waited) == {release_tag_newest.TIMEOUT_S}
