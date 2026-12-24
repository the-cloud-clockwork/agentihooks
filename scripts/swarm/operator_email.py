import asyncio
import json
import subprocess

MAIL_TO = "AGENTIHOOKS_OPERATOR_EMAIL"
GATEWAY_KEY = "MCP_KEY_GATEWAY"
GATEWAY_URL = "LANGFUSE_MCP_URL"
TOOL = "notifications-send_email"
TIMEOUT_S = 10


def send(subject: str, text: str, environ: dict, repo: str) -> str:
    """An empty answer when sent, else why not."""
    to = environ.get(MAIL_TO) or _git_email(repo)
    if not to:
        return f"no operator email: set {MAIL_TO}"
    from hooks.integrations import mailer

    if not mailer.EmailClient.get_client().reachable():
        return _notify(to, subject, text, environ)
    result = mailer.send_email(to, subject, body=text)
    return "" if result.success else f"email failed: {result.error}"


def _notify(to: str, subject: str, text: str, environ: dict) -> str:
    bearer, url = environ.get(GATEWAY_KEY), environ.get(GATEWAY_URL)
    for name, value in ((GATEWAY_KEY, bearer), (GATEWAY_URL, url)):
        if not value:
            return f"email failed: the SMTP relay is unreachable and {name} is not set"
    try:
        reply = gateway_send(url, bearer, {"to": to, "subject": subject, "body": text})
    except Exception as exc:
        return f"email failed: the gateway notifications tool raised {exc}"
    return "" if reply.get("status") == "sent" else f"email failed: the gateway answered {json.dumps(reply)}"


async def _send(url: str, bearer: str, arguments: dict) -> dict:
    from scripts import mcp_client

    result = await mcp_client.gateway_call(url, bearer, "notifications", TOOL, arguments, TIMEOUT_S)
    texts = mcp_client.texts(result)
    if result.is_error:
        raise RuntimeError(texts[0] if texts else "an error")
    reply = json.loads(texts[0]) if texts else {}
    if not isinstance(reply, dict):
        raise RuntimeError(f"a reply that is not an object: {texts[0]}")
    return reply


def gateway_send(url: str, bearer: str, arguments: dict) -> dict:
    return asyncio.run(_send(url, bearer, arguments))


def _git_email(repo: str) -> str:
    try:
        found = subprocess.run(["git", "-C", repo, "config", "user.email"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return found.stdout.strip()
