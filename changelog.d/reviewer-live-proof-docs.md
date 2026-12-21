### Added

- Document the release tag link form `review post` and `review read` both accept, the merge queue group commit
  link form `review post` alone accepts, the once-per-group post count, and pin that
  `scripts/swarm/merge_queue.py`'s own import set excludes `scripts.review`.

### Fixed

- `review post` on a merge queue group commit now stores each finding at the member pull request's own live
  head instead of the group's commit, so `review read` finds and marks it through the pull request's own url.
  A finding a group post stored before this fix stays under the group's commit key, unreachable through
  `review read`, until its 30 day record expires.
