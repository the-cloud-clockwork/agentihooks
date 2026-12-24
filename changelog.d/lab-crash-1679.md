### Fixed

- A lab check's completed update of a grade that ended a thousand units without a verdict no longer crashes its pytest worker in the full gate: writing an object once published it by hard link after a durable replace's fsync pair on every one of the grade's units, which took the test past the gate's per-test timeout under coverage; the staging write now skips that pair, since only the hard link must be atomic.
