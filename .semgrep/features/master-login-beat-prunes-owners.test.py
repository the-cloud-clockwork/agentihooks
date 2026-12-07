# ruleid: master-login-beat-prunes-owners
def beat(redis, local_id):
    logins = _master_login_inventory()
    registry.beat(redis, local_id, {"master_logins": logins})


# ruleid: master-login-beat-prunes-owners
def beat(redis, local_id):
    logins = _master_login_inventory()
    registry.beat(redis, local_id, {"master_logins": logins})
    master_claude_login.prune_all()


# ok: master-login-beat-prunes-owners
def beat(redis, local_id):
    master_claude_login.prune_all()
    logins = _master_login_inventory()
    registry.beat(redis, local_id, {"master_logins": logins})
