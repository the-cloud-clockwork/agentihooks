import os
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import jwt
import requests

from scripts.ci_budget.rate_limit import LIMITED, SECONDARY_WAIT
from scripts.swarm_v2.workspaces import identity

REFUSED = "GitHub App cannot supply scoped contents write credentials"
TOO_MANY = 429
LIMITED_STATUSES = (403, TOO_MANY)


class GitAuthRefused(ValueError):
    """GitHub refused a token: the status it answered, and when it may be asked again if that was a rate limit."""

    def __init__(self, message: str, status_code: int | None = None, limited_until: float | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.limited_until = limited_until


def limited_until(response: requests.Response) -> float | None:
    """Return the epoch second from which GitHub may be asked again after it refused a request for a rate limit, None
    for any other answer. The wait is the retry time it names, else the reset of a used up allowance, else a minute."""
    if response.status_code not in LIMITED_STATUSES:
        return None
    retry, reset = response.headers.get("retry-after", ""), response.headers.get("x-ratelimit-reset", "")
    used_up = response.headers.get("x-ratelimit-remaining") == "0"
    if retry.isdecimal():
        return time.time() + int(retry)
    if used_up and reset.isdecimal():
        return max(time.time(), int(reset)) + 1
    if used_up or response.status_code == TOO_MANY or LIMITED.search(response.text):
        return time.time() + SECONDARY_WAIT
    return None


class GitHubAppAuth:
    def __init__(self, project: str | None = None, *, permissions: Mapping[str, str] | None = None) -> None:
        self.project = identity(f"https://{project}").lower() if project is not None else None
        self.permissions = (
            dict(permissions) if permissions is not None else {"contents": "write"} if project is not None else None
        )
        self.app_id = os.environ["GITHUB_APP_ID"]
        self.installation = os.environ["GITHUB_APP_INSTALLATION_ID"]
        self.key = os.environ["GITHUB_APP_PRIVATE_KEY"]
        self.cached: tuple[str, float] | None = None

    def get_token(self) -> str:
        now = int(time.time())
        if self.cached is not None and now < self.cached[1] - 300:
            return self.cached[0]
        signed = jwt.encode({"iat": now - 60, "exp": now + 600, "iss": self.app_id}, self.key, algorithm="RS256")
        response = requests.post(
            f"https://api.github.com/app/installations/{self.installation}/access_tokens",
            headers={"Authorization": f"Bearer {signed}"},
            json=self.scope(),
            timeout=10,
        )
        if response.status_code != 201:
            raise GitAuthRefused(
                self.refusal(f"GitHub answered {response.status_code}"),
                status_code=response.status_code,
                limited_until=limited_until(response),
            )
        data = response.json()
        if not self.granted(data):
            raise GitAuthRefused(self.refusal("GitHub answered 201 with a token outside that scope"))
        expiry = datetime.fromisoformat(data["expires_at"]).timestamp()
        self.cached = (data["token"], expiry)
        return self.cached[0]

    def scope(self) -> dict[str, list[str] | dict[str, str]]:
        """Return the token request body: the project's repository and the requested permissions, if any."""
        scope: dict[str, list[str] | dict[str, str]] = {}
        if self.project:
            scope["repositories"] = [self.project.rsplit("/", 1)[1]]
        if self.permissions is not None:
            scope["permissions"] = self.permissions
        return scope

    def granted(self, data: dict[str, Any]) -> bool:
        """Return whether the minted token holds the project's repository alone and every requested permission."""
        if self.project:
            expected = self.project.removeprefix("github.com/")
            if {repo["full_name"].lower() for repo in data["repositories"]} != {expected}:
                return False
        permissions = self.permissions or {}
        return all(data["permissions"].get(key) == value for key, value in permissions.items())

    def refusal(self, answer: str) -> str:
        """Return the refusal text: the permissions the token asked for, or installation when none, and the answer."""
        asked = " and ".join(f"{name} {level}" for name, level in (self.permissions or {}).items())
        scope = f"scoped {asked}" if asked else "installation"
        return f"GitHub App cannot supply {scope} credentials: {answer}"
