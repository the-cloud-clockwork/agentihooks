"""agentihooks hive create: one hive's antoncore files from the antoncore hive template."""

import math
from dataclasses import dataclass
from string import Template

from scripts.hive import admission, auth

TEMPLATE_PATH = "k8s/templates/agentihooks-hive.yaml"
FILE_MARK = "#@ file: "
LAN_IP_ANNOTATION = "metallb.universe.tf/loadBalancerIPs"
SHARED_IP_ANNOTATION = "metallb.universe.tf/allow-shared-ip"
SHARED_IP_KEY = "agentihooks-swarm"
SSH_PORT_FIRST = 2222
MAX_AGENTS = 28
AGENT_CPU_M = admission.AGENT_CENTI * 10 * 100 // admission.HOST_PERCENT
HIVE_MB = 512
CPU_REQUEST_M = 8000


@dataclass(frozen=True)
class Hive:
    name: str
    record: str
    ssh_port: int
    node: str
    lan_ip: str
    max_agents: int = MAX_AGENTS


def _cpu(millis: int) -> str:
    return f"{millis}m" if millis % 1000 else str(millis // 1000)


def _memory_limit(agents: int) -> int:
    """MiB for each agent under which the hive itself and every agent fit below the admission's memory line."""
    return math.ceil((admission.AGENT_MB * agents + HIVE_MB) * 100 / (admission.HOST_PERCENT * agents))


def check_agents(template: str, max_agents: int) -> None:
    """Refuse a number of agents the template would leave out of the files."""
    if max_agents != MAX_AGENTS and "${max_agents}" not in template:
        raise auth.HiveError(f"the hive template has no place for --max-agents {max_agents}; it fixes the number")


def render(template: str, hive: Hive) -> dict[str, str]:
    limit = hive.max_agents * AGENT_CPU_M
    try:
        text = Template(template).substitute(
            name=hive.name,
            record=hive.record,
            ssh_port=str(hive.ssh_port),
            node=hive.node,
            lan_ip=hive.lan_ip,
            max_agents=str(hive.max_agents),
            cpu_limit=_cpu(limit),
            cpu_request=_cpu(min(CPU_REQUEST_M, limit)),
            memory_limit=str(_memory_limit(hive.max_agents)),
        )
    except KeyError as exc:
        raise auth.HiveError(f"the hive template names an unknown placeholder {exc}") from None
    except ValueError as exc:
        raise auth.HiveError(f"the hive template has a malformed placeholder ({exc})") from None
    files: dict[str, list[str]] = {}
    lines = None
    for line in text.splitlines(keepends=True):
        if line.startswith(FILE_MARK):
            lines = files.setdefault(line.removeprefix(FILE_MARK).strip(), [])
        elif lines is not None:
            lines.append(line)
    if not files:
        raise auth.HiveError(f"the hive template names no file with a {FILE_MARK.strip()} line")
    return {path: "".join(body) for path, body in files.items()}


def paths(template: str, name: str) -> set[str]:
    return {
        Template(line.removeprefix(FILE_MARK).strip()).safe_substitute(name=name)
        for line in template.splitlines()
        if line.startswith(FILE_MARK)
    }


def lan_address(services: list[dict]) -> str:
    found = {
        _annotations(service).get(LAN_IP_ANNOTATION)
        for service in services
        if _annotations(service).get(SHARED_IP_ANNOTATION) == SHARED_IP_KEY
    } - {None}
    if len(found) != 1:
        raise auth.HiveError(
            f"the {SHARED_IP_KEY} LAN services name {len(found)} addresses ({', '.join(sorted(found))}); expected one"
        )
    return found.pop()


def next_port(services: list[dict], lan_ip: str) -> int:
    taken = {
        port.get("port")
        for service in services
        if lan_ip in str(_annotations(service).get(LAN_IP_ANNOTATION)).split(",")
        for port in (service.get("spec") or {}).get("ports") or []
    }
    port = SSH_PORT_FIRST
    while port in taken:
        port += 1
    return port


def kept_port(services: list[dict], name: str) -> int | None:
    for service in services:
        if (service.get("metadata") or {}).get("name") == f"{name}-ssh-lan":
            ports = (service.get("spec") or {}).get("ports") or []
            return ports[0].get("port") if ports else None
    return None


def _annotations(service: dict) -> dict:
    return (service.get("metadata") or {}).get("annotations") or {}
