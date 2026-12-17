### Fixed

- Grade each hierarchy CPU load shard against a base of the same architecture measured on the same runner: server CPU per request side by side within a bound computed from recorded same code pairs, and the absolute budget on runs taken alone within a recorded, capped same code tolerance, so a saturated runner no longer turns the gate red on unchanged code.
