from collections.abc import Mapping


class Hive:
    @property
    def auth(self):
        from scripts.hive import auth

        return auth

    @property
    def registry(self):
        from scripts.hive import registry

        return registry

    @property
    def launch(self):
        from scripts.hive import launch

        return launch

    @property
    def reports(self):
        from scripts.hive import reports

        return reports

    @property
    def herdr_stats(self):
        from scripts.hive import herdr_stats

        return herdr_stats

    @property
    def headroom(self):
        from scripts.hive import headroom

        return headroom


def saved_redis_url(environ: "Mapping[str, str]") -> str | None:
    from scripts.hive import cli

    return cli.saved_redis_url(environ)
