"""Live check that the newest published dev chart stops beside the volume of an older chart's own Redis."""

from unittest.mock import patch

from scripts.feature_checks import chart_refuses_redis

TOLD = f'value: "apps/{chart_refuses_redis.CLAIM}"'
RULE = "resources: [persistentvolumeclaims]"
PAGE = "docs/getting-started/kubernetes-quick-start.md"


class Cluster:
    """A Kubernetes API that answers every call with one status."""

    def __init__(self, status: int) -> None:
        self.status = status

    def send(self, _method: str, _path: str) -> tuple[int, dict[str, str]]:
        return self.status, {}


def refusal(status: int) -> str:
    """What the start says on an empty store when the API answers the question for the old claim with status."""
    from scripts.events.config import OLD_VOLUME_ENV
    from scripts.inbox import old_volume
    from scripts.swarm_v2.kubernetes.client import KubeHttp

    def reached(*_: object) -> Cluster:
        return Cluster(status)

    with patch.object(KubeHttp, "in_cluster", reached):
        try:
            old_volume.refuse({OLD_VOLUME_ENV: f"apps/{chart_refuses_redis.CLAIM}"})
        except old_volume.OldKeys as error:
            return str(error)
    return ""


def stops() -> bool:
    """Whether the published chart tells its first start step the old claim and lets it read that claim, and the start
    is refused with the guide page while the claim exists and goes on without it."""
    with chart_refuses_redis.published() as chart:
        plain = chart_refuses_redis.helm("template", "swarm", chart, "--namespace", "apps")
    wired = plain.returncode == 0 and TOLD in plain.stdout and RULE in plain.stdout
    return wired and PAGE in refusal(200) and not refusal(404)
