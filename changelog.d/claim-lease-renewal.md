### Fixed

- A hub admitted agent no longer loses its claim when its pass's reap step is cut or never starts. While a pass holds the tick lock, every unfinished agent's claim lease is renewed now and then every two minutes, each on a thread of its own, so the claim outlives one lease whatever a round's steps do and no step's own budget clock ever runs while a renewal is in progress.
