"""Live check that a login signed with the installed controller claims may ask any stream to leave a message server and
no hive member login may, read from the signed logins themselves."""

from typing import Any, cast

MOVE = "$JS.API.STREAM.PEER.EVACUATE.PROBE"


def _may_move(claims: dict[str, Any]) -> bool:
    from scripts.events import nats_names, nkey

    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    return nats_names.permits(nkey.encode_jwt(account, user.public, "probe", claims), MOVE)


def only_the_controller() -> bool:
    from scripts.hive import nats_grant

    members = (
        nats_grant.member_claims("UPROBE"),
        nats_grant.member_claims("UPROBE", ("probe",), member="probe", master=True, state_admin=True),
    )
    return _may_move(cast(Any, nats_grant).controller_claims()) and not any(map(_may_move, members))
