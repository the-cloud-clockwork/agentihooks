import asyncio
from typing import Any

watch: Any = None


class Keeper:
    settings: Any

    def look_kept(self) -> None:
        return None

    async def looks_and_leaves_no_trace(self) -> Any:
        # ruleid: keeper-leaves-each-look-on-its-disk
        view = await asyncio.to_thread(watch.read, self.settings.monitors)
        return view

    async def leaves_its_hour_only_after_other_work(self) -> Any:
        # ruleid: keeper-leaves-each-look-on-its-disk
        view = await asyncio.to_thread(watch.read, self.settings.monitors)
        found = list(view.streams)
        self.look_kept()
        return found

    async def looks_and_leaves_its_hour(self) -> Any:
        # ok: keeper-leaves-each-look-on-its-disk
        view = await asyncio.to_thread(watch.read, self.settings.monitors)
        self.look_kept()
        return view
