### Fixed

- A restart of the services no longer makes an agent start late: a hive whose ask for a start got no answer asks again at once instead of up to 11 seconds later, a hub that stops answers the asks it took and leaves new ones to the other hub, and the loops of a fresh hub give way while it answers a start.
