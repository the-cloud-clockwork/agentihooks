### Fixed

- The records client runs a step again when it failed on values read at two moments, reads several keys as of one moment, lists every key that is held, keeps ends right when the host's clock is corrected, and tells its listeners when the keys moved or NATS dropped the connection.
