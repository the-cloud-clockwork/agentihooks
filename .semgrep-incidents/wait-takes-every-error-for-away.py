import urllib.error
import urllib.request
from typing import Any

from scripts.hive import auth
from scripts.hive.auth import HiveAway
from scripts.swarm import gate_wait
from scripts.swarm.gate_wait import reached


def waits_on_every_error(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "controller start", away=lambda error: isinstance(error, OSError))


def waits_on_every_error_of_the_address(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "hub", away=lambda error: isinstance(error, (urllib.error.URLError, OSError)))


def calls_every_error_away(request: Any) -> Any:
    try:
        return urllib.request.urlopen(request)
    except (urllib.error.URLError, OSError) as exc:
        # ruleid: wait-takes-every-error-for-away
        raise auth.HiveAway("the hive is unreachable") from exc


def waits_on_whatever_comes(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "hub", away=lambda error: True)


def waits_on_every_exception(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "hub", away=lambda error: isinstance(error, Exception))


def calls_every_error_away_without_naming_it(request: Any) -> Any:
    try:
        return urllib.request.urlopen(request)
    except OSError:
        # ruleid: wait-takes-every-error-for-away
        raise auth.HiveAway("the hive is unreachable")


def calls_every_error_away_under_an_imported_name(request: Any) -> Any:
    try:
        return urllib.request.urlopen(request)
    except OSError as exc:
        # ruleid: wait-takes-every-error-for-away
        raise HiveAway("the hive is unreachable") from exc


def waits_on_what_is_away(ledger: Any) -> Any:
    # ok: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "controller start", away=gate_wait.unanswered)


def waits_on_the_hive(enroll: Any) -> Any:
    # ok: wait-takes-every-error-for-away
    return gate_wait.reached(enroll, "hive join", away=lambda error: isinstance(error, auth.HiveAway))


def names_what_is_away(request: Any) -> Any:
    # ok: wait-takes-every-error-for-away
    try:
        return urllib.request.urlopen(request)
    except (urllib.error.URLError, OSError) as exc:
        refusal = auth.HiveAway if gate_wait.unanswered(exc) else auth.HiveError
        raise refusal("the hive is unreachable") from exc


def waits_on_every_error_under_its_bare_imported_name(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return reached(ledger, "controller start", away=lambda error: isinstance(error, OSError))


def _always_away(error: Any) -> bool:
    return True


def waits_on_a_named_predicate(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "hub", away=_always_away)


def calls_every_exception_away(request: Any) -> Any:
    try:
        return urllib.request.urlopen(request)
    except Exception as exc:
        # ruleid: wait-takes-every-error-for-away
        raise auth.HiveAway("the hive is unreachable") from exc


def waits_on_a_union_of_errors(ledger: Any) -> Any:
    # ruleid: wait-takes-every-error-for-away
    return gate_wait.reached(ledger, "hub", away=lambda error: isinstance(error, OSError | TimeoutError))
