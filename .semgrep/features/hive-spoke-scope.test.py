def _loop(environ: Mapping[str, str]) -> None:
    config = replace(BusConfig.from_environ(environ), provision=False)
    bus = factory.open_bus(config)
    try:
        runtime = LocalHerdrRuntime(worker_runtime())
        # ruleid: feature-hive-spoke-scope
        run(connect(), bus, runtime, commands.hive_id(), lanes(environ.get(EXCLUDED_ENV)))
    finally:
        bus.close()


def _loop(environ: Mapping[str, str]) -> None:
    config = replace(BusConfig.from_environ(environ), provision=False)
    bus = factory.open_bus(config)
    try:
        runtime = LocalHerdrRuntime(worker_runtime())
        # ok: feature-hive-spoke-scope
        run(scoped(connect(), config.credentials), bus, runtime, commands.hive_id(), lanes(environ.get(EXCLUDED_ENV)))
    finally:
        bus.close()
