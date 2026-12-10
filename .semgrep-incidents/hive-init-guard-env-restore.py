def run_init_without_restore(args, installer):
    targets = ("claude", "codex")
    for index, target in enumerate(targets):
        target_args = target
        # ruleid: hive-init-guard-env-restore
        installer.cmd_init_unified(target_args)


def run_init_with_restore(args, installer):
    targets = ("claude", "codex")
    guarded_env = _snapshot_guard_env()
    for index, target in enumerate(targets):
        target_args = target
        _restore_guard_env(guarded_env)
        # ok: hive-init-guard-env-restore
        installer.cmd_init_unified(target_args)


def single_call_outside_a_loop(args, installer):
    # ok: hive-init-guard-env-restore
    installer.cmd_init_unified(args)
