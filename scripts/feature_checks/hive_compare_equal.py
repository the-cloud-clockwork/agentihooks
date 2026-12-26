"""Live check that hive compare accepts the names of one side alone and still tells of a needed name a hive lacks."""

NEEDED = "OTEL_METRICS_EXPORTER"
WORKSTATION_ALONE = "SMTP_USER"
HIVE_ALONE = "HIVE_BUNDLE_REF"


def _told(names: list[str]) -> list[str]:
    """The differences of a made up hive that reports ``names`` from a made up workstation."""
    from scripts.hive import config

    base = {"settings": [NEEDED, WORKSTATION_ALONE]}
    return config.differences(base, {"settings": names}, ("settings",), "base")


def tells_needed_name() -> bool:
    """Whether the hive reads equal without the workstation's own name, and different without the needed one."""
    return not _told([NEEDED, HIVE_ALONE]) and _told([HIVE_ALONE]) == [f"settings missing {NEEDED}"]
