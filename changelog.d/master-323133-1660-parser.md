### Fixed

- The recorded swarm parser catches up with `swarm done`'s `--commit` option: its base, builder and argument vectors cover `--commit` and its mutual exclusion with `--pr`.
- `cmd_done` moves its choice between a direct landing's refusal and a pull request's refusal into `done_gate.refuse`, keeping `scripts/swarm/cli.py` under the parser's separate-module size headroom.
