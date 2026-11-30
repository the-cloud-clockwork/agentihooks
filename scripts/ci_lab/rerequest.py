"""agentihooks ci lab rerequest: grade the head of a neutral lab check again through the signed lab notice.

GitHub delivers a check run's rerequest only to the App that owns the run, and the App that posts the lab's checks
subscribes to no webhook event, so a rerequest through GitHub never reaches the lab. This command reads the check run
with the caller's GitHub token, refuses one that is not a neutral lab/<gate> check on the current head of an open pull
request, and posts the signed notice the webhook receiver records as that head's rerequested check run, which the
scheduler grades again.
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Mapping
from http.client import HTTPException
from typing import Any

from scripts.ci_lab import head_notice
from scripts.ci_lab.webhooks import CHECK_PREFIX, NOTICE_SECRET_ENV, RERUN
from scripts.swarm import github_reads

CALLER = "ci.lab.rerequest"
READ_TIMEOUT_S = 30
NEUTRAL = "neutral"
CHECK_RUN = re.compile(r"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/runs/(?P<id>[0-9]+)")
USAGE = "name the check run as https://github.com/OWNER/REPO/runs/ID"
Reader = Callable[[str], Mapping[str, Any]]


def declare(parser: argparse.ArgumentParser) -> None:
    """Declare the ci lab rerequest argument: the check run's url as GitHub shows it."""
    parser.add_argument("check_run")


def read(endpoint: str) -> Mapping[str, Any]:
    """Return one GitHub REST object read through the audited GitHub reads."""
    args = ["api", endpoint]
    answer = github_reads.rest(CALLER, args, capture_output=True, text=True, check=True, timeout=READ_TIMEOUT_S)
    return json.loads(answer.stdout)


def refusal(run: Mapping[str, Any]) -> str:
    """Return why a check run cannot be rerequested, empty for a neutral lab/<gate> check on its pull request's head."""
    name, pulls = run["name"], run["pull_requests"]
    if not str(name).startswith(f"{CHECK_PREFIX}/"):
        return f"{name} is not a {CHECK_PREFIX}/<gate> check"
    if run["conclusion"] != NEUTRAL:
        return f"{name} concluded {run['conclusion']}; only a neutral lab check lost units to grade again"
    if not pulls:
        return f"{name} names no open pull request"
    if pulls[0]["head"]["sha"] != run["head_sha"]:
        return f"pull request {pulls[0]['number']} moved on to {pulls[0]['head']['sha']}, which grades on its own"
    return ""


def notice(environ: Mapping[str, str], run: Mapping[str, Any]) -> urllib.request.Request | None:
    """Return the signed rerequest notice of a check run's head, or None when the environment does not name the
    receiver, the lab notice secret and the actor."""
    url, secret = environ.get(head_notice.URL_ENV), environ.get(NOTICE_SECRET_ENV)
    actor = environ.get(head_notice.ACTOR_ENV)
    if not (url and secret and actor):
        return None
    pull = run["pull_requests"][0]
    fields: dict[str, str | int] = {
        "repo": str(run["html_url"]).rsplit("/runs/", 1)[0],
        "head": run["head_sha"],
        "base": pull["base"]["sha"],
        "actor": actor,
        "action": RERUN,
        "pull_number": pull["number"],
    }
    return head_notice.notice(url, secret.encode(), fields)


def command(
    arguments: argparse.Namespace, environ: Mapping[str, str], reader: Reader, opener: Callable[..., Any]
) -> int:
    """Rerequest a neutral lab check's head, print the receiver's answer and return 0 once it accepted the notice;
    return 2 for a check run not named by its url and 1 for every other refusal or failure."""
    named = CHECK_RUN.fullmatch(arguments.check_run)
    if named is None:
        sys.stderr.write(f"ci lab rerequest: {USAGE}\n")
        return 2
    try:
        run = reader(f"repos/{named['repo']}/check-runs/{named['id']}")
    except (subprocess.SubprocessError, ValueError) as error:
        sys.stderr.write(f"ci lab rerequest: cannot read check run {named['id']}: {error}\n")
        return 1
    if refused := refusal(run):
        sys.stderr.write(f"ci lab rerequest: {refused}\n")
        return 1
    request = notice(environ, run)
    if request is None:
        names = f"{head_notice.URL_ENV}, {NOTICE_SECRET_ENV} and {head_notice.ACTOR_ENV}"
        sys.stderr.write(f"ci lab rerequest: set {names} to reach the lab\n")
        return 1
    try:
        with opener(request, timeout=head_notice.TIMEOUT_S) as answer:
            status = answer.status
    except (OSError, ValueError, HTTPException) as error:
        sys.stderr.write(f"ci lab rerequest: the lab receiver did not accept the notice: {error!r}\n")
        return 1
    print(f"lab rerequest of {run['head_sha']} for pull request {run['pull_requests'][0]['number']} answered {status}")
    return 0
