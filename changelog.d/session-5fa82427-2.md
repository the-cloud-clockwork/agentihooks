### Fixed

- An agent outside a swarm is counted under the class of the folder it was started in. The class followed the folder the session worked in last, so an agent of a package that had moved to another repository was counted under the installed profile.
- A Codex agent that still waits for its first message is counted, a minute after its start. It has no session until then and was left out.
