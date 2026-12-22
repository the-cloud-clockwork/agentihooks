### Added

- A guard for the master role refuses a pull request into dev from a swarm master and its sub agents in the repositories whose dev takes a direct push, and names the direct path: push the branch, run Proofs, rebase and push to dev. It runs once a condition file calls it; that file waits for the operator's words.

### Changed

- The local test guard's refusal and the delivery line every session starts with now send work straight to dev after the branch's Proofs runs, with no pull request.
- A new master is told that what the previous master told the operator is its own word: it carries on from it and tells him when a check breaks it. Working decisions stay claims to verify.

### Fixed

- A seat's inbox items are delivered only in its own session. A sub agent's tool call no longer takes them.
