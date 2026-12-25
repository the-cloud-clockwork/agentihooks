class Red:
    def cmd_wait(store, args):
        held = named(args)
        if held is not None:
            check(held)
        # ruleid: run-wait-learns-suite-at-declaration
        idle.declare_wait(store.redis, args.slug, name, until, args.reason, at, on=held)


class Clean:
    def cmd_wait(store, args):
        held = named(args)
        if held is not None:
            check(held)
            if held["kind"] == "checks" and waits.run_wait.RUN_URL.fullmatch(held["target"]):
                waits.run_wait.learn_suite(held)
        at = now_ms()
        # ok: run-wait-learns-suite-at-declaration
        idle.declare_wait(store.redis, args.slug, name, until, args.reason, at, on=held)


class Elsewhere:
    def block(store, args):
        # ok: run-wait-learns-suite-at-declaration
        idle.declare_wait(store.redis, args.slug, name, until, args.note, at, on=held)
