"""Live check that the worker hive chart has its pods ask a host name with a dot as it is before any search domain. It
reads the chart of the checkout the code runs from and asks no service."""

import yaml

CHART = "deploy/helm/agentihooks-swarm/templates/worker-hive.yaml"
START = "\n      dnsConfig:\n"
WANTED = {"options": [{"name": "ndots", "value": "1"}]}


def asked_first() -> bool:
    """Whether the one DNS setting of the hive pods is one dot; CannotTell where the code runs without its chart."""
    from scripts.feature_checks import shipped_file
    from scripts.swarm.lab_start_check import CannotTell

    chart = shipped_file.ROOT / CHART
    if not chart.is_file():
        raise CannotTell("this install ships no chart of the worker hive")
    _, *settings = chart.read_text(encoding="utf-8").split(START)
    blocks = [
        "\n".join(line for line in setting.split("\n      {{")[0].split("\n") if line.startswith(" " * 8))
        for setting in settings
    ]
    return [yaml.safe_load(block) for block in blocks] == [WANTED]
