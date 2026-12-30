from collections.abc import Mapping

from scripts.quick.guard import QuickError


def _named(reference: str, harness: str, environ: Mapping[str, str]) -> str:
    prefix = "AH_CC_TOKEN_" if harness == "claude" else "AH_CX_TOKEN_"
    name = f"{prefix}{reference.removeprefix(prefix)}"
    environ = {key: value for key, value in environ.items() if key == name}
    if harness == "claude":
        from scripts.claude_quota_balancer import RoutingError, credential_for_slug, discover_credentials

        try:
            return credential_for_slug(discover_credentials(environ), reference.removeprefix("AH_CC_TOKEN_")).account
        except RoutingError as error:
            raise QuickError("named Claude authentication reference is unavailable") from error
    from scripts.codex_router import token_accounts

    for account in token_accounts(environ):
        if reference in (account.name, account.env_name):
            return account.name
    raise QuickError("named Codex authentication reference is unavailable")


def claude_registered(environ: Mapping[str, str]) -> bool:
    """Whether the operator registered an account that a routed Claude seat can start on."""
    from scripts import operator_env
    from scripts.claude_quota_balancer import discover_credentials

    active = dict(environ)
    operator_env.fill(active)
    return bool(discover_credentials(active))


def selections(value: str, harnesses: list[str], environ: Mapping[str, str]) -> list[tuple[str, str]]:
    from scripts import operator_env

    values = value.split(",")
    if len(values) == 1:
        values *= len(harnesses)
    if len(values) != len(harnesses):
        raise QuickError(f"authentication needs one choice or {len(harnesses)} engineer choices")
    active = dict(environ)
    operator_env.fill(active)
    result: list[tuple[str, str]] = []
    for choice, harness in zip(values, harnesses):
        if choice in ("routed", "default", "api"):
            result.append(("default", "") if harness == "program" else (choice, ""))
        elif choice.startswith("named:") and choice != "named:":
            result.append(
                ("default", "")
                if harness == "program"
                else ("named", _named(choice.removeprefix("named:"), harness, active))
            )
        else:
            raise QuickError("authentication must be routed, default, api or named:reference")
    return result


def master_auth(environ: Mapping[str, str]) -> str:
    """The master's own real authentication: api when it runs unrouted on an inherited API gateway token, else the
    default a routed Claude seat starts on."""
    from hooks.context.account_sessions import API_ACCOUNT, UNROUTED, environment_account
    from scripts.routing import claude_api

    account = environment_account(environ)
    if account == API_ACCOUNT or (account == UNROUTED and claude_api.provider(environ)):
        return API_ACCOUNT
    return "routed"


def default_auth(environ: Mapping[str, str]) -> str:
    """routed, unless the master itself runs on an inherited API token: how the master runs decides, a registered
    account or not, because a token master has no claude ai login such an account could fall back to."""
    from hooks.context.account_sessions import API_ACCOUNT

    return API_ACCOUNT if master_auth(environ) == API_ACCOUNT else "routed"
