"""Live check that the proof of the hive image waits for a drain mark its hive has not written yet instead of failing on
it."""

import re

SCRIPT = "deploy/worker/kind-proof.sh"
POLL = "if registry.show(store.redis, os.environ['HIVE']).get('draining') == 'yes':"
WORKER = r'registry\.show\(client, os\.environ\["WORKER_MEMBER"\]\)(\S*)'


def tolerated() -> bool:
    """Whether the poll and the reading of the worker's member both take a record without the mark."""
    from scripts.feature_checks import shipped_file

    script = shipped_file.text(SCRIPT)
    return POLL in script and re.findall(WORKER, script) == ['.get("draining",']
