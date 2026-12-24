### Fixed

- The writer lock workflow is back at content its frozen registry accepts; the announced removal of its tick and feature suite jobs waits for its own release before it lands on dev again.
- The pull request API scan test names the files `scripts/ci_select.py` now reaches through `tests/test_redis_double_gate.py`: `scripts/swarm/redis_wire.py` and `tests/store_double.py`, none of which calls the GitHub API.
