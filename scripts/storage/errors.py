"""The errors a call to the swarm's storage raises, whichever store answers. No store's client is loaded here.

They are no OSError, RuntimeError or TimeoutError, because the code around a store catches those for the network's own.
"""


class StoreError(Exception):
    """A storage call failed."""


class StoreGone(StoreError):
    """The store cannot be reached or dropped the connection."""


class LoginRefused(StoreGone):
    """The store refused the login."""


class NoSettings(StoreGone):
    """This process holds no settings that reach the store: trying again changes nothing."""


class StoreSilent(StoreError):
    """The store did not answer in time."""


class StoreRefused(StoreError):
    """The store answered with a refusal of the command."""


class NotPermitted(StoreRefused):
    """The login may not run this command or touch this key."""


class LoginMalformed(StoreRefused):
    """The login was sent in a form the store does not take."""


class BadValue(StoreError):
    """A value of a kind the store cannot hold."""


class Changed(StoreError):
    """A watched key changed before the transaction ran."""


class LockFailed(StoreError, ValueError):
    """A lock could not be taken, kept or given back."""


class LockLost(LockFailed):
    """The lock is held by someone else by now."""
