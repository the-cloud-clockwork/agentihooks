"""Every store step runs its body on NATS records, so no source file holds a Redis script text or sends one to a client."""

import ast
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
TEXT = re.compile(r"\bredis\.(?:p?call|error_reply|status_reply)\s*\(")
SENT_BY = frozenset({"eval", "evalsha", "eval_ro", "evalsha_ro", "register_script", "script_load", "execute_command"})


def script_lines(source: str) -> list[int]:
    """The lines where a file holds a script text or calls a client's method that runs one."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and TEXT.search(node.value))
        or (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SENT_BY)
    )


@pytest.mark.feature("no-store-script-texts")
def test_no_source_file_holds_a_script_text_or_sends_one() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "scripts/*.py", "hooks/*.py"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    files = [name for name in listed.stdout.split("\0") if name and (ROOT / name).is_file()]
    assert {"scripts/inbox/record_step.py", "scripts/swarm/store.py", "hooks/_redis.py"} <= {*files}
    held = {name: lines for name in files if (lines := script_lines((ROOT / name).read_text(encoding="utf-8")))}
    assert held == {}


@pytest.mark.feature("no-store-script-texts")
@pytest.mark.parametrize(
    "source",
    [
        "TAKE = \"return redis.call('GET', KEYS[1])\"\n",
        "SCRIPT = '''\nlocal held = redis.pcall('GET', KEYS[1])\n'''\n",
        "def text(name):\n    return f\"redis.call('DEL', '{name}')\"\n",
        "NOT_HERE = \"return redis.error_reply('no')\"\n",
        "def run(client, text):\n    return client.eval(text, 0)\n",
        "def load(client, text):\n    return client.register_script(text)\n",
        "def send(client, text):\n    return client.execute_command('EVAL', text, 0)\n",
    ],
)
def test_a_planted_script_is_found(source: str) -> None:
    assert script_lines(source)


@pytest.mark.feature("no-store-script-texts")
@pytest.mark.parametrize(
    "source", ["value = eval('1 + 1')\n", "KIND = 'redis.run_step'\n", "client.run_step(body, ('key',))\n"]
)
def test_source_without_a_script_is_left_alone(source: str) -> None:
    assert script_lines(source) == []


@pytest.mark.feature("no-store-script-texts")
def test_a_step_hands_its_body_and_keys_to_the_client_and_never_asks_for_another_way() -> None:
    from scripts.inbox.record_step import step

    def body(commands: object) -> str:
        return "body"

    client = SimpleNamespace(run_step=lambda ran, keys: (ran, keys))
    assert step(client, body, ("a", "b")) == (body, ("a", "b"))
    assert step(client, body) == (body, ())
    with pytest.raises(AttributeError, match="run_step"):
        step(SimpleNamespace(eval=lambda *args: "script"), body, ("a",))
