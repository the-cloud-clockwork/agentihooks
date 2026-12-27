from typing import Any


def keeps_what_its_settings_name(self: Any, view: Any) -> list[Any]:
    # ruleid: keeper-finds-its-streams-from-the-servers
    return [view.streams[name] for name in self.settings.streams if name in view.streams]


def asks_only_the_named_streams_whether_one_stopped(settings: Any, stopped: Any) -> bool:
    # ruleid: keeper-finds-its-streams-from-the-servers
    return any(stopped(name) for name in settings.streams)


def keeps_what_the_servers_hold(view: Any) -> list[Any]:
    # ok: keeper-finds-its-streams-from-the-servers
    return [one for one in view.streams.values() if one.wanted > 1]


async def home(settings: Any, view: Any) -> list[str]:
    # ruleid: keeper-finds-its-streams-from-the-servers
    return [name for name in settings.streams if name in view.streams]


class Keeper:
    settings: Any

    async def home(self, view: Any) -> list[str]:
        # ok: keeper-finds-its-streams-from-the-servers
        return [name for name in self.settings.streams if name in view.streams]
