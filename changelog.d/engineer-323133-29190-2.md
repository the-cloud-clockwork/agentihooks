### Fixed

- A swarm lane no longer starts agents past its cap: the hub now holds the offers it only logged before, as `30 of 30 ci agents`, with the delivery unspent, and a hive takes no offer of a full lane. The fresh session check `lane-cap-at-hub-claim` proves both on the installed build.
