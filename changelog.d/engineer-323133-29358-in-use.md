### Changed

- The clock of the stored claude ai logins holds back a slot whose login running sessions read, until one renewal by sign in has succeeded or the login ends within four days. It says so once in `login-check.log`, with the latest time it starts. A refused login still starts at once.
- `agentihooks claude login --list` and the login table of the Hives panel say in use for a slot that sessions read, with their number, and until when its renewal waits. The list called such a slot free when no master held it.
