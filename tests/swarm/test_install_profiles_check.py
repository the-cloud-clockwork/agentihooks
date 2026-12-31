import subprocess
import sys
from pathlib import Path

import pytest

from scripts.swarm import fresh_proof

pytestmark = pytest.mark.feature("install-profiles-once")


@pytest.mark.feature("install-profiles-once")
def test_install_profiles_once_is_registered_and_passes() -> None:
    assert "install-profiles-once" in fresh_proof.CHECKS
    assert fresh_proof.CHECKS["install-profiles-once"]()


@pytest.mark.feature("install-profiles-once")
@pytest.mark.parametrize(
    "fault",
    ["duplicate", "ignored-defer", "freshness", "brain", "endpoint", "headers", "non-runtime", "one-seat", "tools"],
)
def test_install_profiles_check_rejects_lost_behavior(tmp_path: Path, fault: str) -> None:
    from scripts.feature_checks import install_profiles

    plants = {
        "duplicate": (
            "from hooks.lifecycle import reinstall\n"
            "def old_init(python, root):\n"
            "    return reinstall._install(python, root, 'init')\n"
            "patch.object(reinstall, 'run_init', old_init).start()\n"
        ),
        "ignored-defer": (
            "from scripts import init_profiles\n"
            "def render_anyway(args, render, target):\n"
            "    render(target)\n"
            "patch.object(init_profiles, 'render_homes', render_anyway).start()\n"
        ),
        "endpoint": (
            "from scripts.profiles import brain_server\n"
            "original = brain_server.proxied\n"
            "def conflate(servers, environ, state):\n"
            "    shared = {**servers['agentihooks'], 'url': 'https://shared.example.invalid/mcp'}\n"
            "    return original({**servers, 'agentihooks': shared}, environ, state)\n"
            "patch.object(brain_server, 'proxied', conflate).start()\n"
        ),
        "headers": (
            "from scripts.profiles import brain_server\n"
            "original = brain_server.proxied\n"
            "def conflate(servers, environ, state):\n"
            "    headers = {**servers['agentihooks']['headers'], 'X-Check-Mode': 'first'}\n"
            "    shared = {**servers['agentihooks'], 'headers': headers}\n"
            "    return original({**servers, 'agentihooks': shared}, environ, state)\n"
            "patch.object(brain_server, 'proxied', conflate).start()\n"
        ),
        "freshness": (
            "from scripts.profiles import render\npatch.object(render, '_claude_fresh', return_value=False).start()\n"
        ),
        "brain": (
            "from contextlib import nullcontext\n"
            "from scripts.profiles import brain_server\n"
            "patch.object(brain_server, 'install_answers', nullcontext).start()\n"
        ),
        "one-seat": (
            "from scripts.profiles import render\npatch.object(render, '_seat', side_effect=lambda key: key).start()\n"
        ),
        "tools": (
            "from scripts.profiles import browser\n"
            "def named():\n"
            "    return {'command': browser.server_python(), 'args': ['-I', '-m', browser.__name__]}\n"
            "patch.object(browser, 'spec', named).start()\n"
        ),
        "non-runtime": (
            "from hooks.lifecycle import reinstall\npatch.object(reinstall, '_acts_on', return_value=True).start()\n"
        ),
    }
    code = (
        "from unittest.mock import patch\n" + plants[fault] + "from pathlib import Path\n"
        "from scripts.feature_checks.install_profiles import played\n"
        "result = played(Path.home())\n"
        "print('held' if result else 'refused')\n"
        "raise SystemExit(0 if result else 1)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=install_profiles.ROOT,
        env=install_profiles.environment(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1:] == ["refused"], result.stdout + result.stderr
