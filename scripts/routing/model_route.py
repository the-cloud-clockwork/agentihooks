"""The model a Claude launch really gets, decided before its route is reported.

An expert runs on Fable or does not start: its account's missing or old Fable reading is read again at once, a spent
account gives way to the next one, and the launch is refused by name when none is left. Every other lane may fall back
to the swarm's model, and the swap is told in the route report the agent's record is made from.
"""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from scripts import claude_quota_balancer as quota
from scripts.swarm import effort_range, expert_launch

if TYPE_CHECKING:
    from scripts.claude_quota_balancer import RouteDecision

READ_S = 25
SWAP = "model_swap"


def _expert_on_fable(args: list[str], environ: Mapping[str, str]) -> bool:
    asked = quota.requested_model(args, quota.claude_home(environ) / "settings.json", environ)
    return environ.get(effort_range.LANE_ENV) == expert_launch.LANE and expert_launch.MODEL in asked.lower()


def refusal(
    automatic: bool, error: quota.RoutingError, args: list[str], environ: Mapping[str, str]
) -> tuple[bool, quota.RoutingError]:
    """Whether a refused launch may still go to the bare login, and the refusal it reports. An expert whose accounts
    were read never goes there; a machine with only its own login still starts one there, on Fable. A named account
    its quota line closes keeps that reason."""
    named = str(error).startswith(expert_launch.NO_FABLE)
    if not _expert_on_fable(args, environ) or not (named or error.results):
        return automatic, error
    if named or not automatic:
        return False, error
    return False, quota.RoutingError(f"{expert_launch.NO_FABLE}: {error}", error.results)


def placed(
    decision: "RouteDecision",
    args: list[str],
    environ: Mapping[str, str],
    *,
    claude_bin: str,
    exclude: Iterable[str] = (),
) -> tuple["RouteDecision", list[str], dict[str, str]]:
    """The account and arguments a pooled launch runs with, and what its route report tells of them."""
    if _expert_on_fable(args, environ):
        decision = fable_account(decision, environ, claude_bin=claude_bin, exclude=exclude)
    final, swap = settled(args, decision.account, environ)
    return decision, final, {"account": decision.account, **swap}


def settled(args: list[str], account: str, environ: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """The launch arguments with the model the account can run, and the report field that names a swap."""
    final = quota.model_launch_args(args, account, environ)
    if final is args:
        return args, {}
    asked = quota.requested_model(args, quota.claude_home(environ) / "settings.json", environ)
    _, reason = quota.model_eligibility(account, asked, environ)
    return final, {SWAP: f"{asked} to {quota.requested_model(final)}: {reason}"}


def fable_account(
    decision: "RouteDecision",
    environ: Mapping[str, str],
    *,
    claude_bin: str,
    exclude: Iterable[str] = (),
) -> "RouteDecision":
    """The account an expert's Fable launch runs on: the one chosen, or the next one that can run Fable. RoutingError
    names why none can. A launch that moves gives back the hub slot of the account it leaves."""
    from hooks.context.account_sessions import sessions_by_account
    from scripts.hive import account_slots

    allowed, reason = quota.model_eligibility(decision.account, expert_launch.MODEL, environ)
    if not allowed and reason.startswith(quota.UNREAD) and decision.credential is not None:
        quota.collect_results(
            [decision.credential],
            include_fable=True,
            refresh=True,
            timeout=READ_S,
            environ=environ,
            claude_bin=claude_bin,
        )
        allowed, reason = quota.model_eligibility(decision.account, expert_launch.MODEL, environ)
    if allowed:
        return decision
    try:
        found = quota.select_credential(
            {**environ, **quota.operator_env.block_tokens()},
            include_fable=True,
            claude_bin=claude_bin,
            sessions=sessions_by_account(),
            exclude=[*exclude, decision.account],
            timeout=READ_S,
        )
    except quota.RoutingError as exc:
        raise quota.RoutingError(f"{expert_launch.NO_FABLE}: {decision.account}: {reason}; {exc}", exc.results) from exc
    if hive := environ.get(account_slots.HIVE_ENV):
        account_slots.release(hive, environ[account_slots.EXECUTION_ENV], quota.HARNESS, decision.account)
    return found
