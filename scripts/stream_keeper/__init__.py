"""Keeps the streams of the swarm led after the message servers come back from a power cut.

A copy of a stream whose snapshot is ahead of its records waits for a leader and never stands for election; when most
copies wait, the stream has no leader and nothing ends that by itself. The keeper sees it, secures every copy, reads
the newest record of every subject out of the secured copies, gets the stream to lead again, writes back what the
leading copy lacks, reads back that nothing of the copies is missing and only then opens the swarm.
"""
