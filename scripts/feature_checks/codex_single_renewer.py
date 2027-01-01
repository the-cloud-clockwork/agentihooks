import os

from scripts import aicode_tokens, codex_authority
from scripts.hive import names


def read() -> bool:
    selected = codex_authority.configured()
    own = codex_authority.machine()
    if not names.valid(selected) or not names.valid(own):
        return False
    return aicode_tokens.refresh_authority(os.environ) == (own == selected)
