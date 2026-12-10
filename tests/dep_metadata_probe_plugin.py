import faulthandler
import json
import os
import time

import pytest

from tests.dep_inputs import DepInputs

original_finish = DepInputs.pytest_sessionfinish


def sampled_finish(self: DepInputs, session: pytest.Session | None) -> None:
    self.folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    cpu = time.process_time()
    record = {"pid": os.getpid(), "started": started, "tests": len(self.tests)}
    destination = self.folder / f"finish-{os.getpid()}.json"
    destination.write_text(json.dumps(record))
    with (self.folder / f"finish-stacks-{os.getpid()}.txt").open("w") as stack:
        faulthandler.dump_traceback_later(2, repeat=True, file=stack)
        try:
            original_finish(self, session)
        finally:
            faulthandler.cancel_dump_traceback_later()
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
