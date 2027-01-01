from scripts import codex_authority
from scripts.hive import names


def read() -> bool:
    selected = codex_authority.configured()
    if not selected:
        return False
    foreign = names.fresh({selected})
    return (
        codex_authority.permits("true", selected, selected)
        and not codex_authority.permits("true", selected, foreign)
        and not codex_authority.permits("false", selected, selected)
    )
