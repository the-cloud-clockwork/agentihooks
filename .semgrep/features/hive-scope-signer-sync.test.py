# ruleid: feature-hive-scope-signer-sync
def _scope(args):
    bao, path = _signer(args)
    return member_swarms.backfill(redis_client(), bao, path, args.swarm)


# ok: feature-hive-scope-signer-sync
def _scope(args):
    bao, path = _signer(args)
    return member_swarms.backfill(redis_client(), bao, path, args.swarm, target=member_swarms.sync_target(os.environ))


# ruleid: feature-hive-scope-signer-sync
def backfill(redis, bao, path, named, target=None):
    added = assign(bao, path, scope.members(redis), swarms(redis, named), create=True)
    listed = ", ".join(added) if added else "no member"
    return f"OpenBao {openbao_kv.MOUNT}/{path}: wrote {FIELD} for {listed}"


# ok: feature-hive-scope-signer-sync
def backfill(redis, bao, path, named, target=None):
    added = assign(bao, path, scope.members(redis), swarms(redis, named), create=True)
    listed = ", ".join(added) if added else "no member"
    return "; ".join([f"OpenBao {openbao_kv.MOUNT}/{path}: wrote {FIELD} for {listed}", *(sync(target) if added else [])])
