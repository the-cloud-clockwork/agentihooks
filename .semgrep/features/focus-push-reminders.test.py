# ruleid: feature-swarm-focus-id-push
def push(inbox, deadline, agents, found, at):
    text = " ".join(found)
    lines = []
    for agent in agents:
        if agent.state in TERMINAL_STATES:
            continue
        inbox.send(agent.name, text, deadline=deadline, ref=f"{REF}:{at}", fyi=True)
    return lines


# ruleid: feature-swarm-focus-id-push
def push(inbox, deadline, agents, found, at):
    text = "\n".join([HEADING, " ".join(found)])
    lines = []
    for agent in agents:
        if agent.state in TERMINAL_STATES:
            continue
        inbox.send(agent.name, text, deadline=deadline, ref=f"{REF}:{at}", fyi=True)
    return lines


# ruleid: feature-swarm-focus-id-push
def push(inbox, deadline, agents, found, at):
    text = " ".join(found)
    lines = []
    for agent in agents:
        if not recipient(agent):
            continue
        inbox.send(agent.name, text, deadline=deadline, ref=f"{REF}:{at}", fyi=True)
    return lines


# ok: feature-swarm-focus-id-push
def push(inbox, deadline, agents, found, at):
    text = "\n".join([HEADING, " ".join(found)])
    lines = []
    for agent in agents:
        if not recipient(agent):
            continue
        inbox.send(agent.name, text, deadline=deadline, ref=f"{REF}:{at}", fyi=True)
    return lines
