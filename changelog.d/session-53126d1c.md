### Added

- `AGENTIHOOKS_PANE_RESTORE=true` turns on pane restore. The first interactive bash of a herdr pane then records each
  typed command in a private journal of that pane, and a Claude or Codex session adds its conversation to it.
- `agentihooks pane last` shows a pane's last command and what a restore would run. `agentihooks pane restore` runs it
  again: an agent launch comes back as it was typed, on its conversation, and `--route SLUG` brings it back on another
  account.
- After a herdr server restart the first prompt of a pane reruns an agent launch, or a command named in
  `AGENTIHOOKS_PANE_RESTORE_AUTO`, that was still running. Any other command is named in one line. A pane a launcher
  started is never rerun, and nothing runs when text was already typed into the pane or when herdr did not bring the
  pane back from its saved session.

### Changed

- With pane restore on, a session that a typed command started reports
  `agentihooks pane restore --agent KIND --conversation ID --pane ADDRESS` to herdr as its resume command, also on a
  stored claude ai login. A session another agent started in that pane reports nothing, so herdr keeps the command
  of the pane's own agent. A swarm pane, `AGENTIHOOKS_RESUME_LAUNCHER` and a pane a launcher started report what they reported before.
- With pane restore on, `ignoredups` leaves `HISTCONTROL` in a pane shell and `ignoreboth` becomes `ignorespace`: the
  shell removes a repeated history entry itself at the next prompt.
