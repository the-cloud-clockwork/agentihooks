"""Live check that the installed hive unit text, written with a PATH that begins with a guard folder of a rendered home,
names neither that folder nor one below /mnt and still names the folder of a tool the service starts."""

from scripts.feature_checks import stand_in_path


def own_path() -> bool:
    from scripts.hive import daemon
    from scripts.profiles.homes import HOMES

    with stand_in_path.session(f"{HOMES}/ended/rm-guard", "herdr") as (guard, tools):
        stand_in_path.plant(guard, "herdr")
        text = daemon.unit("/installed/bin/agentihooks")
    return str(tools) in text and str(guard) not in text and "/mnt" not in text
