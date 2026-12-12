# ruleid: slave-prompt-builder-missing
SEATS = {MASTER: build_master, DISPATCH: build_dispatcher, expert_launch.LANE: build_expert}

# ruleid: slave-prompt-builder-missing
SEATS = {MASTER: build_master, SLAVE: build_master}

# ok: slave-prompt-builder-missing
SEATS = {MASTER: build_master, DISPATCH: build_dispatcher, expert_launch.LANE: build_expert, SLAVE: build_slave}

# ok: slave-prompt-builder-missing
OTHER_SEATS = {MASTER: build_master}
