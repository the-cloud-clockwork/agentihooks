"""One message to a topic of an ntfy server, with the login of the environment when it names one."""

import base64
import http.client
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

NTFY_USER, NTFY_PASS = "NTFY_USER", "NTFY_PASS"
TITLE, AUTHORIZATION, TIMEOUT_S = "Title", "Authorization", 10


def ntfy(
    url: str, title: str, text: str, environ: Mapping[str, str], opener: Callable[..., Any] = urllib.request.urlopen
) -> str:
    """An empty answer when posted, else why not."""
    headers = {TITLE: title, "User-Agent": "agentihooks"}
    user, password = environ.get(NTFY_USER), environ.get(NTFY_PASS)
    if user and password:
        headers[AUTHORIZATION] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    request = urllib.request.Request(url, data=text.encode(), headers=headers)
    try:
        with opener(request, timeout=TIMEOUT_S):
            return ""
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return f"ntfy failed: {exc}"
