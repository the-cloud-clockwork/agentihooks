### Fixed

- The CI lab books 4 GiB for a mutation unit instead of 3, so a worker runs three of them at once. Units that held up to 5 GiB no longer bring a worker near its 16 GiB limit.
