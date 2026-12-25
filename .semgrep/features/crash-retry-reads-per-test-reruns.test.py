def crash_retry(config, crashitem):
    # ruleid: feature-crash-retry-reads-per-test-reruns
    config.getoption("reruns", 0)
    # ok: feature-crash-retry-reads-per-test-reruns
    config.failures_db.get_test_reruns(crashitem)
