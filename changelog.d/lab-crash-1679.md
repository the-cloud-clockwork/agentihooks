### Fixed

- Two lab check tests that record a thousand units' worth of objects no longer crash their pytest worker in the full gate: each object write spent a durable replace's fsync pair, which took the test past the gate's per-test timeout under coverage. The two tests now open their local object store with durable=False, so the staging write skips that pair and the hard link alone publishes the object; every other caller, and a store opened the usual way, keeps the fsync pair unchanged.
