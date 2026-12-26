### Changed

- The page tests start Chrome in one place, `tests/swarm_ledger/chrome.py`. Chrome keeps its shared memory in `/dev/shm` when that has the room, and in files under `/tmp` as before when it has not. Playwright asks Chrome to stay away from `/dev/shm`, so a page test run wrote gigabytes of short lived files to the drives of the CI machines.
