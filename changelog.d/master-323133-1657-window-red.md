### Changed

- The window that "keep going" opens for a master now closes at the first compaction of that session: the context limit and the handoff preparation are back, one line tells the master, and only the operator can open it again. The compaction of a sub agent closes nothing.

### Fixed

- A sentence that only speaks of "this keep going" no longer opens the window.
