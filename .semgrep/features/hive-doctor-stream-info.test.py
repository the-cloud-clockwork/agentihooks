# ruleid: feature-hive-doctor-stream-info
def member_claims(swarms: tuple[str, ...]) -> dict:
    publish = [subject for swarm in swarms for subject in swarm_publish(swarm)]
    return {"pub": {"allow": publish}}


# ok: feature-hive-doctor-stream-info
def member_claims(swarms: tuple[str, ...]) -> dict:
    publish = [subject for swarm in swarms for subject in swarm_publish(swarm)]
    publish += [subject for swarm in swarms for subject in doctor_publish(swarm)]
    return {"pub": {"allow": publish}}
