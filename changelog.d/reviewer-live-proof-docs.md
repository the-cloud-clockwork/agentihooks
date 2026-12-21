### Added

- Document the release tag and merge queue group commit link forms `review post` and `review read` accept, the
  once-per-group post count, and pin that `scripts/swarm/merge_queue.py` never reads the review record store.

### Fixed

- `review post` on a merge queue group commit now stores each finding at the member pull request's own live
  head instead of the group's commit, so `review read` finds and marks it through the pull request's own url.
