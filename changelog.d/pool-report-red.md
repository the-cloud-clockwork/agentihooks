### Fixed

- The caller compatibility report names the class pool of a job whose runner chooses between a Docker pool and its batch pool, such as the mutation statistics job, instead of calling its pool unreadable. An unrelated pair of pool labels still calls it unreadable.
