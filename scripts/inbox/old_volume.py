"""The volume claim of the Redis an older chart started, looked for before a store nobody set up is opened.

Argo CD renders the chart without reading the cluster, so only a started process can see that an update left the old
keys behind. It asks for that one claim and never changes it.
"""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from scripts.events.config import OLD_VOLUME_ENV
from scripts.storage.errors import StoreGone
from scripts.swarm_v2.kubernetes.client import KubeHttp

FOUND = (
    "the swarm's store in NATS is empty and the volume claim {claim} of this release's old Redis still exists in "
    "namespace {namespace}, so this start stops and opens nothing. Move the keys with release 2.17.1581, the last one "
    "that carries python -m scripts.inbox.records_move, as docs/getting-started/kubernetes-quick-start.md says under "
    "Move a release off its Redis. To start without the old keys, set controller.oldVolumeCheck to false"
)
UNKNOWN = (
    "the swarm's store in NATS is empty and this start cannot tell whether the volume claim {claim} of an old Redis "
    "exists in namespace {namespace}: {reason}. It opens nothing before it knows; controller.oldVolumeCheck set to "
    "false starts without asking"
)


class OldKeys(StoreGone):
    """The store is empty while the volume that held the keys is still there: trying again changes nothing."""


def refuse(environ: Mapping[str, str]) -> None:
    """Refuse to open an empty store beside the claim the settings name; with none named there is nothing to ask."""
    namespace, _, claim = environ.get(OLD_VOLUME_ENV, "").partition("/")
    if not claim:
        return
    path = f"/api/v1/namespaces/{quote(namespace)}/persistentvolumeclaims/{quote(claim)}"
    try:
        api: Any = KubeHttp.in_cluster(environ)
        status: int = api.send("GET", path)[0]
    except KeyError as error:
        raise StoreGone(UNKNOWN.format(claim=claim, namespace=namespace, reason=f"{error} is not set")) from error
    except OSError as error:
        raise StoreGone(UNKNOWN.format(claim=claim, namespace=namespace, reason=error)) from error
    if status == 200:
        raise OldKeys(FOUND.format(claim=claim, namespace=namespace))
    if status != 404:
        reason = f"the Kubernetes API answered {status}"
        raise StoreGone(UNKNOWN.format(claim=claim, namespace=namespace, reason=reason))
