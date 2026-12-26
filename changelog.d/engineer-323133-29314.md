### Changed

- A session gets the whole text of a seat cron once, and again after a compaction or a change of the text. Every other firing arrives as one line with the cron's name and the command that prints the whole text.
