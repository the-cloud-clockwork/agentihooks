### Changed

- Agents open a pull request into `main`, `master` or `v1` with no operator phrase and no counter; merging into them stays with CI. The local test guard opens local runs while a master's troubleshooting mode is open. Rule texts never split a delivery, send an oversize delivery to the master, and no longer hold the swarm tick to a one minute cadence.
