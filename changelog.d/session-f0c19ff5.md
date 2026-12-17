### Fixed

- Grade each hierarchy CPU load shard against a base of the same architecture measured on the same runner: server CPU per request side by side within a bound computed from recorded same code pairs. Grade the absolute budget once, on the median of the five shards' runs taken alone within a recorded, capped same code tolerance, so one saturated shard no longer turns the gate red on unchanged code; a base median over the budget is red as an unfit environment, and fewer than five measured shards is red.
