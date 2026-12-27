### Changed

- Pane restore is on by default. Every herdr pane shell that sources the managed block records its last typed command
  and brings it back after a herdr restart, with nothing to set. `AGENTIHOOKS_PANE_RESTORE=false` (or `0`, `no`, `off`)
  switches it off.
