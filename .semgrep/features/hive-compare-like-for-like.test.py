# ruleid: feature-hive-compare-like-for-like
def publish(redis: object, repos: list[str]) -> None:
    found = snapshot(environ, home, state, repos)
    save(found)


# ok: feature-hive-compare-like-for-like
def publish(redis: object, repos: list[str]) -> None:
    found = snapshot(environ, home, state, _repositories(redis, repos))
    save(found)


# ok: feature-hive-compare-like-for-like
def publish(redis: object, repos: list[str]) -> None:
    found = snapshot(environ, home, state, _repositories(redis, repos), _base_settings(redis))
    save(found)


# ruleid: feature-hive-compare-like-for-like
def publish(redis: object, repos: list[str]) -> None:
    found = snapshot(environ, home, state, repos, _base_settings(redis))
    save(found)


# ruleid: feature-hive-compare-like-for-like
def publish(redis: object, repos: list[str]) -> None:
    found = snapshot(environ, home, _repositories(redis, repos), repos)
    save(found)


# ruleid: feature-hive-compare-like-for-like
def _settings(names: set[str]) -> list[str]:
    return sorted(names)


# ok: feature-hive-compare-like-for-like
def _settings(names: set[str]) -> list[str]:
    return sorted(names - PER_HIVE_SETTINGS)
