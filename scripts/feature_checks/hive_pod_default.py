"""Live check that the installed package tells the pods of a hive apart on a machine that sets nothing."""

from unittest.mock import patch


def told_apart() -> bool:
    """Whether a hive names its pod with no setting and names none once the setting turns that off."""
    from scripts.hive import pod_identity, registry

    with patch.object(registry, "member_name", return_value="pod-0"):
        unset, off = pod_identity.own({}), pod_identity.own({pod_identity.SETTING: "false"})
    return unset == {pod_identity.FIELD: "pod-0"} and off == {}
