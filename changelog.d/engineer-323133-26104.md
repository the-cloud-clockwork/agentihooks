### Fixed

- The coordination module groups page no longer lists the backup and restore drill as failing, since a CI restore drill runs it, and marks four groups unknown whose only evidence was a step that ran. The test refuses a member line it cannot read (#16146).
