from scripts.lifecycle import html_service


def started_without_asking(save_only: bool) -> None:
    if not save_only:
        # ruleid: page-service-started-without-a-service-manager
        html_service.ensure_running()


def started_where_a_service_manager_runs(save_only: bool, served: bool) -> None:
    if served and not save_only:
        # ok: page-service-started-without-a-service-manager
        html_service.ensure_running()
