import faulthandler
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.dep_inputs import DepInputs

original_finish = DepInputs.pytest_sessionfinish


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None, object, object]:
    import threading
    import traceback

    before = {thread.ident for thread in threading.enumerate()}
    if item.name == "test_timer_callbacks_receive_the_current_lease_guard":
        from typing import Any
        from unittest.mock import patch

        from scripts.hub import runner

        hubs: list[runner.HubRunner] = []
        original_init = runner.HubRunner.__init__

        def tracked_init(hub: runner.HubRunner, *args: Any, **kwargs: Any) -> None:
            original_init(hub, *args, **kwargs)
            hubs.append(hub)

        with patch.object(runner.HubRunner, "__init__", tracked_init):
            result = yield
        cleanup = []
        for hub in hubs:
            thread = hub._detacher
            was_alive = thread is not None and thread.is_alive()
            hub.stop()
            alive = thread is not None and thread.is_alive()
            cleanup.append({"before": was_alive, "after": alive})
            assert not alive
        folder = Path(os.environ["DEP_INPUTS_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cleanup.json").write_text(json.dumps(cleanup))
        assert len(hubs) == 1
    else:
        result = yield
    frames = sys._current_frames()
    found = [
        {
            "name": thread.name,
            "ident": thread.ident,
            "native_id": thread.native_id,
            "daemon": thread.daemon,
            "stack": traceback.format_stack(frames[thread.ident]),
        }
        for thread in threading.enumerate()
        if thread.ident not in before and thread.ident in frames
    ]
    if found:
        folder = Path(os.environ["DEP_INPUTS_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "new-threads.jsonl").open("a") as output:
            output.write(json.dumps({"test": item.nodeid, "threads": found}) + "\n")
    return result


def sampled_finish(self: DepInputs, session: pytest.Session | None) -> None:
    self.folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    cpu = time.process_time()
    record = {"pid": os.getpid(), "started": started, "tests": len(self.tests)}
    destination = self.folder / f"finish-{os.getpid()}.json"
    destination.write_text(json.dumps(record))
    with (self.folder / f"finish-stacks-{os.getpid()}.txt").open("a") as stack:
        faulthandler.register(signal.SIGUSR2, file=stack, all_threads=True)
        sampler = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import os,signal,sys,time\n"
                "for index in range(300):\n"
                " time.sleep(2)\n"
                " with open(sys.argv[2], 'a') as output:\n"
                "  output.write(f'Sample {index} monotonic {time.monotonic()}\\n')\n"
                " os.kill(int(sys.argv[1]),signal.SIGUSR2)\n",
                str(os.getpid()),
                stack.name,
            ]
        )
        try:
            original_finish(self, session)
        finally:
            sampler.terminate()
            sampler.wait(timeout=10)
            faulthandler.unregister(signal.SIGUSR2)
            record.update(seconds=time.monotonic() - started, cpu=time.process_time() - cpu)
            destination.write_text(json.dumps(record))


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> object:
    before = len(items)
    result = yield
    folder = os.environ.get("DEP_INPUTS_DIR")
    if folder:
        options = config.option
        from pathlib import Path

        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(folder, f"selection-{os.getpid()}.json").write_text(
            json.dumps(
                {
                    "before": before,
                    "after": len(items),
                    "args": config.args,
                    "collectonly": options.collectonly,
                    "keyword": options.keyword,
                    "markexpr": options.markexpr,
                    "shard": getattr(options, "shard", None),
                    "deselect": options.deselect,
                    "worker": getattr(config, "workerinput", {}).get("workerid"),
                }
            )
        )
    return result


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    from pathlib import Path

    folder = Path(os.environ["DEP_INPUTS_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    options = session.config.option
    (folder / f"session-{os.getpid()}.json").write_text(
        json.dumps(
            {
                "exitstatus": exitstatus,
                "testscollected": session.testscollected,
                "testsfailed": session.testsfailed,
                "args": session.config.args,
                "collectonly": options.collectonly,
                "keyword": options.keyword,
                "markexpr": options.markexpr,
                "deselect": options.deselect,
                "plugins": [
                    name for name, plugin in session.config.pluginmanager.list_name_plugin() if plugin is not None
                ],
            }
        )
    )


DepInputs.pytest_sessionfinish = sampled_finish
