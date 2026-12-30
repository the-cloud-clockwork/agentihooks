### Fixed

- `--auth api` works when the API endpoint and token stand only in the master's own shell: `agentihooks init-agent`, `quick up`, `quick relaunch` and a quick handoff hand them to the new agent through a private file its launcher removes before the harness starts. `quick status` shows `api_start`, the command to run in the master's pane, for an api seat that is down.
