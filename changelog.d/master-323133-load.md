### Changed

- The ledger load check runs one base and head pair at the same time and grades the read server's busiest CPU window against the base beside it. It goes red only when the head is over the 1.0 core budget and over the base by the same code margin, so a slow runner no longer fails unchanged code.
