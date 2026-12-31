from collections.abc import Mapping

from scripts import codex_login


def hands_the_key_to_a_session(tokens: Mapping[str, str]) -> dict[str, str]:
    # ruleid: feature-agentup-codex-slot
    return {"AH_CX_REFRESH_one": tokens["refresh_token"]}


def reads_the_key_when_there_is_one(tokens: Mapping[str, str]) -> str:
    # ruleid: feature-agentup-codex-slot
    return tokens.get("refresh_token", "")


def takes_the_key_from_the_environment(environ: Mapping[str, str], name: str) -> str:
    # ruleid: feature-agentup-codex-slot
    return environ[f"{codex_login.REFRESH_PREFIX}{name}"]


def hands_the_access_token(tokens: Mapping[str, str]) -> dict[str, str]:
    # ok: feature-agentup-codex-slot
    return {"AH_CX_TOKEN_one": tokens["access_token"]}
