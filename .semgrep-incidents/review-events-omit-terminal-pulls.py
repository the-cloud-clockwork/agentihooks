# ruleid: review-events-omit-terminal-pulls
OPEN_ONLY = {"pull.opened": "pr", "release.published": "rel"}

# ruleid: review-events-omit-terminal-pulls
NO_CLOSE = {"pull.opened": "pr", "pull.merged": "merged"}

# ruleid: review-events-omit-terminal-pulls
NO_MERGE = {"pull.opened": "pr", "pull.closed": "closed"}

# ok: review-events-omit-terminal-pulls
KINDS = {"pull.opened": "pr", "pull.merged": "merged", "pull.closed": "closed", "release.published": "rel"}

# ok: review-events-omit-terminal-pulls
RELEASES = {"release.published": "rel"}
