"""Pod deletion cost on lab workers: the scheduler marks a worker's pod busy while the worker holds a lease, so a
ReplicaSet scale down removes idle workers first."""

import http.client
import json
import ssl
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from scripts.swarm_v2.kubernetes.client import ACCOUNT, KubeHttp

__all__ = [
    "ANNOTATION",
    "AUTHORIZATION",
    "BUSY",
    "CONTENT_TYPE",
    "MERGE_PATCH",
    "SERVICE_HOST",
    "TIMEOUT_S",
    "Images",
    "KubePods",
    "OwnImage",
    "PodImages",
    "Pods",
    "pod_images",
    "unmanaged",
    "unread",
    "worker_pods",
]

ANNOTATION = "controller.kubernetes.io/pod-deletion-cost"
BUSY = "1000"
MERGE_PATCH = "application/merge-patch+json"
CONTENT_TYPE = "Content-Type"
AUTHORIZATION = "Authorization"
SERVICE_HOST = "KUBERNETES_SERVICE_HOST"
TIMEOUT_S = 5
OWN_IMAGE_RETRY_S = 60
Opener = Callable[..., Any]
Pods = Callable[[str, bool], bool]


def unmanaged(pod: str, busy: bool) -> bool:
    """The pods port outside a cluster, where no worker runs as a pod: patch nothing and answer False."""
    return False


@dataclass(frozen=True)
class Images:
    """A pod's declared spec image and the digest its container actually runs."""

    declared: str
    running: str


PodImages = Callable[[str], Images | None]


def unread(pod: str) -> Images | None:
    """The pod images port outside a cluster, where no worker runs as a pod: read nothing."""
    return None


@dataclass(frozen=True)
class KubePods:
    """Merge patches on the lab namespace's pods over the API server, with the service account token."""

    server: str
    namespace: str
    token: Path
    context: ssl.SSLContext
    opener: Opener = urllib.request.urlopen

    def __call__(self, pod: str, busy: bool) -> bool:
        """Patch the pod's deletion cost annotation to the busy cost, or to null to clear it; False when the API
        server refused the patch or could not be reached."""
        body = {"metadata": {"annotations": {ANNOTATION: BUSY if busy else None}}}
        url = f"{self.server}/api/v1/namespaces/{self.namespace}/pods/{quote_plus(pod)}"
        request = urllib.request.Request(url, data=json.dumps(body).encode(), method="PATCH")
        request.add_header(CONTENT_TYPE, MERGE_PATCH)
        try:
            request.add_header(AUTHORIZATION, f"Bearer {self.token.read_text().strip()}")
            with self.opener(request, timeout=TIMEOUT_S, context=self.context):
                return True
        except (OSError, http.client.HTTPException):
            return False

    def images(self, pod: str) -> Images | None:
        """Read the pod's declared and running image over the Kubernetes API with the service account token; None on
        a failed read, a reply that is not the expected shape, no container status yet, or a running image with no
        digest."""
        url = f"{self.server}/api/v1/namespaces/{self.namespace}/pods/{quote_plus(pod)}"
        request = urllib.request.Request(url)
        try:
            request.add_header(AUTHORIZATION, f"Bearer {self.token.read_text().strip()}")
            with self.opener(request, timeout=TIMEOUT_S, context=self.context) as response:
                body = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError):
            return None
        try:
            declared = body["spec"]["containers"][0]["image"]
            running = body["status"]["containerStatuses"][0]["imageID"]
        except (LookupError, TypeError):
            return None
        if not isinstance(declared, str) or not isinstance(running, str) or "@" not in running:
            return None
        return Images(declared, running)


def pod_images(pods: Pods) -> PodImages:
    """Return the pod image reader bound to a KubePods port, else the unmanaged reader."""
    return pods.images if isinstance(pods, KubePods) else unread


class OwnImage:
    """The image this process's own pod runs, with its digest: the declared one when the pod is pinned, else the
    declared name with the running digest. Read at most once in OWN_IMAGE_RETRY_S until it is known, then kept; empty
    while unknown and outside a pod."""

    def __init__(self, read: PodImages, pod: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.read = read
        self.pod = pod
        self.clock = clock
        self.known = ""
        self.retry_at = 0.0

    def __call__(self) -> str:
        if self.known or not self.pod or self.clock() < self.retry_at:
            return self.known
        self.retry_at = self.clock() + OWN_IMAGE_RETRY_S
        if (images := self.read(self.pod)) is not None:
            declared, digest = images.declared, images.running.rpartition("@")[2]
            self.known = declared if "@" in declared else f"{declared}@{digest}"
        return self.known


def worker_pods(environ: Mapping[str, str], account: Path = ACCOUNT) -> Pods:
    """Return the pods client of the service account's namespace inside a cluster, else unmanaged."""
    if SERVICE_HOST not in environ:
        return unmanaged
    api = KubeHttp.in_cluster(environ, account)
    namespace = (account / "namespace").read_text().strip()
    return KubePods(api.server, namespace, api.token_path, api.context)
