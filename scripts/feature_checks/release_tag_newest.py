"""Live check that the release tag of the lab worker, worker, swarm and hive worker images holds the newest release."""

import http.client
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

LATEST = "https://github.com/the-cloud-clockwork/agentihooks/releases/latest"
NAMES = ("ci-lab-worker", "worker", "swarm", "hive-worker")
IMAGES = tuple(f"ghcr.io/the-cloud-clockwork/agentihooks-{name}" for name in NAMES)
TIMEOUT_S = 5


def opened(request: urllib.request.Request, timeout: float = TIMEOUT_S) -> Any:
    """The answer of a public address, waited for at most ``TIMEOUT_S`` whatever the caller allows."""
    return urllib.request.urlopen(request, timeout=min(timeout, TIMEOUT_S))


def newest() -> str:
    """The version GitHub names as the latest release, or CannotTell where it gives no answer."""
    from scripts.swarm.lab_start_check import CannotTell

    try:
        with opened(urllib.request.Request(LATEST, method="HEAD")) as answer:
            address = str(answer.geturl())
    except (OSError, http.client.HTTPException) as error:
        raise CannotTell(f"not read, GitHub gave no answer about the latest release: {error}") from error
    found = re.search(r"/releases/tag/v(\d+\.\d+\.\d+)$", address)
    if found is None:
        raise CannotTell("not read, GitHub names no stable latest release")
    return found[1]


def held() -> bool:
    """Whether each image has one digest under its release tag and under the newest version; CannotTell where the
    registry gives no digest, as while the images of a new release are still being built."""
    from scripts.swarm.lab_start_check import CannotTell
    from scripts.swarm_v2 import image_tag

    def digest(image: str, tag: str) -> str:
        return image_tag.resolve(image, tag, opened)

    tags = (newest(), "release")
    try:
        with ThreadPoolExecutor(len(IMAGES) * len(tags)) as pool:
            wanted, found = (pool.map(digest, IMAGES, [tag] * len(IMAGES)) for tag in tags)
            return list(wanted) == list(found)
    except image_tag.ImageUnresolved as error:
        raise CannotTell(f"not read, {error}") from error
