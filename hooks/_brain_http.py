from __future__ import annotations

from typing import Any

from hooks.common import log


def brain_http_enabled() -> bool:
    """True when BRAIN_URL is set in the environment.

    When running inside a K8s pod (KUBERNETES_SERVICE_HOST set) and BRAIN_URL
    is empty, a critical warning is logged once per process — the file/SSH
    fallback should never be the path of record for fleet pods.
    """
    import os

    try:
        from hooks.config import BRAIN_URL
    except ImportError:
        return False
    enabled = bool(BRAIN_URL)
    if not enabled and os.getenv("KUBERNETES_SERVICE_HOST") and not _K8S_FALLBACK_WARNED["v"]:
        log(
            "brain_http_disabled_in_k8s",
            {
                "msg": "BRAIN_URL unset on a K8s pod — falling back to filesystem. "
                "Wire BRAIN_URL=http://agentibrain-kb-router.<ns>.svc:8080.",
                "severity": "critical",
            },
        )
        _K8S_FALLBACK_WARNED["v"] = True
    return enabled


_K8S_FALLBACK_WARNED: dict[str, bool] = {"v": False}


def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    surface_http_errors: bool = False,
) -> dict[str, Any] | None:
    from hooks.connectors.host import connector_request

    return connector_request(
        method, path, params=params, body=body, extra_headers=extra_headers, surface_http_errors=surface_http_errors
    )


def get(path: str, params: dict[str, Any] | None = None, *, surface_http_errors: bool = False) -> dict[str, Any] | None:
    return _request("GET", path, params=params, surface_http_errors=surface_http_errors)


def post(
    path: str,
    body: dict[str, Any] | None = None,
    *,
    idempotency_key: str | None = None,
    params: dict[str, Any] | None = None,
    surface_http_errors: bool = False,
) -> dict[str, Any] | None:
    headers = {"X-Idempotency-Key": idempotency_key} if idempotency_key else None
    return _request(
        "POST",
        path,
        body=body,
        params=params,
        extra_headers=headers,
        surface_http_errors=surface_http_errors,
    )
