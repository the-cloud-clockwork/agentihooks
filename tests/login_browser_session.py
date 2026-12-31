"""Plays the short session that clicks an authorization page, by its written rules, on the real browser server.

It stands in for `claude`: it takes the same arguments and the same words on stdin, starts the browser server they name,
works the page through the server's own tools and writes the stream a real session writes."""

import json
import re
import subprocess
import sys
import time
from typing import Any, NoReturn

TRIES = 100


class Tools:
    def __init__(self, name: str, entry: dict[str, Any]) -> None:
        self.name, self.calls = name, 0
        self.server = subprocess.Popen(
            [entry["command"], *entry["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        asked = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "session", "version": "1"}}
        self._ask("initialize", asked)
        self._send({"method": "notifications/initialized"})

    def _send(self, message: dict[str, Any]) -> None:
        assert self.server.stdin
        self.server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.server.stdin.flush()

    def _ask(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        self._send({"id": self.calls, "method": method, "params": params})
        assert self.server.stdout
        for line in self.server.stdout:
            answer = json.loads(line)
            if answer.get("id") == self.calls:
                return answer["result"]
        raise SystemExit("the browser server ended")

    def call(self, tool: str, **given: object) -> str:
        result = self._ask("tools/call", {"name": tool, "arguments": given})
        text = "\n".join(part.get("text", "") for part in result["content"])
        call = {"type": "tool_use", "id": str(self.calls), "name": f"mcp__{self.name}__{tool}", "input": given}
        said = {"type": "tool_result", "tool_use_id": str(self.calls), "content": text}
        say({"type": "assistant", "message": {"content": [call]}})
        say({"type": "user", "message": {"content": [{**said, "is_error": bool(result.get("isError"))}]}})
        return text


class Session:
    def __init__(self, tools: Tools, link: str, email: str) -> None:
        self.tools, self.link, self.email = tools, link, email
        self.site = link.partition("/oauth/")[0]

    def tabs(self) -> dict[int, str]:
        listed = self.tools.call("browser_tabs", action="list")
        return {int(index): url for index, url in re.findall(r"^- (\d+): .*\]\((.*)\)$", listed, re.M)}

    def go(self, found: int, old: str = "") -> str:
        """The page of the tab once it shows another heading than ``old``; empty when the tab closed meanwhile."""
        for _ in range(TRIES):
            if found not in self.tabs():
                return ""
            self.tools.call("browser_tabs", action="select", index=found)
            page = self.tools.call("browser_snapshot")
            if heading(page) not in ("", old):
                return page
            time.sleep(0.1)
        raise SystemExit(f"the page after {old!r} did not come")

    def click(self, page: str, label: str) -> None:
        reference = re.search(re.escape(label) + r".*?\[ref=(\w+)\]", page)
        assert reference, f"{label} is not on the page"
        self.tools.call("browser_click", element=label, target=reference[1])

    def end(self, page: str, account: str = "") -> NoReturn:
        for index, url in sorted(self.tabs().items(), reverse=True):
            if url.startswith(self.site):
                self.tools.call("browser_tabs", action="close", index=index)
        self.tools.server.terminate()
        self.tools.server.wait(10)
        say({"type": "result", "structured_output": {"page": page, "account": account}})
        raise SystemExit(0)

    def stops(self, page: str) -> None:
        if "captcha" in page:
            self.end("captcha")
        if 'textbox "Password"' in page:
            self.end("sign_in")

    def through_google(self, page: str) -> str:
        before = self.tabs()
        self.click(page, 'button "Continue with Google"')
        (window,) = self.tabs().keys() - before.keys()
        shown = self.go(window)
        while shown:
            self.stops(shown)
            assert self.email in shown
            chooses = heading(shown) == "Choose an account"
            self.click(shown, f'button "{self.email}"' if chooses else 'button "Continue"')
            shown = self.go(window, heading(shown))
        return self.go(self.own(), heading(page))

    def own(self) -> int:
        return next(index for index, url in self.tabs().items() if url == self.link)

    def work(self) -> None:
        for _ in range(TRIES):
            if self.link in self.tabs().values():
                break
            time.sleep(0.1)
        else:
            self.end("missing_tab")
        page = self.go(self.own())
        self.stops(page)
        if 'button "Continue with Google"' in page:
            page = self.through_google(page)
        shown = re.search(r"Logged in as (\S+)", page)
        account = shown[1] if shown else ""
        if account != self.email:
            self.end("authorize", account)
        self.click(page, 'button "Authorize"')
        self.tools.call("browser_find", regex="/captcha|are you human/i")
        self.end("authorized", account)


def heading(page: str) -> str:
    found = re.search(r'heading "([^"]*)"', page)
    return found[1] if found else ""


def say(event: dict[str, Any]) -> None:
    print(json.dumps(event), flush=True)


def main() -> None:
    asked = sys.stdin.read()
    servers = json.loads(sys.argv[sys.argv.index("--mcp-config") + 1])["mcpServers"]
    ((name, entry),) = servers.items()
    link, email = re.search(r"http://\S+", asked), re.search(r"address is ([\w.]+@[\w.]+\w)", asked)
    assert link and email
    Session(Tools(name, entry), link[0], email[1]).work()


if __name__ == "__main__":
    main()
