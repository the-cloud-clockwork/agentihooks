### Fixed

- A hive daemon step that meets inbox contention is skipped, named on stderr and in the failure report, and tried again on the next beat, so one passing clash no longer ends the hive with every agent on it.
