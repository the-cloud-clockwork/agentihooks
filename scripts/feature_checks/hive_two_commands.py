"""Live check that the reproducible hive page and the throwaway cycle make and remove a hive by hive create and hive
remove alone."""

import re

PAGE = "docs/reference/reproducible-hive.md"
CYCLE = "deploy/worker/kind-cycle.sh"
OTHER_TOOLS = ("kubectl -", "hive-reproduce", "python -m", "herdr machine", "helm ")
WORKSTATION_SETTING = "agentihooks hive set workstation ui=yes"
NAMED = re.compile(r"(?:agentihooks\s+|`)hive\s+([a-z]+(?:-[a-z]+)*)")
MAKE = re.compile(r'^make="(.+)"$', re.M)
RECORDED = re.compile(r'^mark "command: (.+)"$', re.M)


def page_holds(page: str) -> bool:
    """Whether the page names both commands, no other hive command and none of OTHER_TOOLS."""
    return set(NAMED.findall(page)) == {"create", "remove"} and not any(tool in page for tool in OTHER_TOOLS)


def cycle_holds(script: str) -> bool:
    """Whether the cycle records create then remove, and beside them only lists hives and sets its workstation."""
    made = MAKE.findall(script)
    recorded = [made[0] if made and one == "$make" else one for one in RECORDED.findall(script)]
    run = set(NAMED.findall(script.replace(WORKSTATION_SETTING, "")))
    return [NAMED.findall(one) for one in recorded] == [["create"], ["remove"]] and run <= {"create", "remove", "list"}


def named_only() -> bool:
    """Whether both files hold."""
    from scripts.feature_checks import shipped_file

    return page_holds(shipped_file.text(PAGE)) and cycle_holds(shipped_file.text(CYCLE))
