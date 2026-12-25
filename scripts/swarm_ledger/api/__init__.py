from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .services import Services


def handle(handler: object, services: "Services") -> None:
    """Answer one ledger API request; the route code loads with the first one."""
    from . import routes

    routes.handle(handler, services)
