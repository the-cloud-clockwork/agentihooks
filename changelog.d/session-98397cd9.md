### Changed

- Every installed profile has Claude Code's automatic compaction on again, firing at 900,000 tokens: the claude target's settings base sets `DISABLE_AUTO_COMPACT=0` and a 933,000 token window through `autoCompactWindow` and `CLAUDE_CODE_AUTO_COMPACT_WINDOW`. The swarm's own handoff still comes first at its compact limit; a session with no swarm seat no longer runs to the 1,000,000 token limit and stops on "Prompt is too long".
