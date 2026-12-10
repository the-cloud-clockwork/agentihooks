from typing import Any


def _snapshot_guard_env() -> dict[str, str]:
    return {}


def _restore_guard_env(saved: dict[str, str]) -> None:
    pass


def run_init_without_restore(args: Any, installer: Any) -> None:
    targets = ("claude", "codex")
    for index, target in enumerate(targets):
        target_args = target
        # ruleid: hive-init-guard-env-restore
        installer.cmd_init_unified(target_args)


def run_init_with_restore(args: Any, installer: Any) -> None:
    targets = ("claude", "codex")
    guarded_env = _snapshot_guard_env()
    for index, target in enumerate(targets):
        target_args = target
        _restore_guard_env(guarded_env)
        # ok: hive-init-guard-env-restore
        installer.cmd_init_unified(target_args)


def single_call_outside_a_loop(args: Any, installer: Any) -> None:
    # ok: hive-init-guard-env-restore
    installer.cmd_init_unified(args)
