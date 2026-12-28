### Fixed

- Successors and ordinary remote hive launches share pending CPU and memory reservations, so either launch order respects the final resource slot. Failed successors restore their predecessor's pending reservation.
