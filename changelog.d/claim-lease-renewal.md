### Fixed

- A hub admitted agent no longer loses its claim when its pass's reap step is cut or never starts. The pass now renews every unfinished agent's claim lease on its own two minute timer from the pass's step hook, alongside the tick lock's own renewal, so the claim outlives one lease whatever a round's steps do.
