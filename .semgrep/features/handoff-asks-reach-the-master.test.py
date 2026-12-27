class Plain:
    def hold(self, store: object, agent: object, text: str) -> str:
        inbox = InboxStore(store.redis)
        # ruleid: feature-handoff-asks-reach-the-master
        return inbox.send(BY, agent.name, text).id


class Handed:
    def prepare(self, store: object, masters: list[object], text: str) -> None:
        inbox = mailbox(store)
        for master in masters:
            # ruleid: feature-handoff-asks-reach-the-master
            inbox.send(BY, master.name, text)


class Chained:
    def _ask(self, store: object, address: str, text: str) -> str:
        # ruleid: feature-handoff-asks-reach-the-master
        return InboxStore(store.redis).send(SENDER, address, text).id


class Kept:
    def hold(self, store: object, agent: object, text: str) -> str:
        if agent.name:
            inbox = InboxStore(store.redis, keep_seat=True)
            # ok: feature-handoff-asks-reach-the-master
            item = inbox.send(BY, agent.name, text)
            return item.id
        return ""

    def prepare(self, store: object, masters: list[object], text: str) -> None:
        inbox = InboxStore(store.redis, keep_seat=True)
        for master in masters:
            # ok: feature-handoff-asks-reach-the-master
            inbox.send(BY, master.name, text)

    def _ask(self, store: object, address: str, text: str) -> str:
        # ok: feature-handoff-asks-reach-the-master
        return InboxStore(store.redis, keep_seat=True).send(SENDER, address, text).id


def _retire(store: object, lead: str, text: str) -> None:
    # ok: feature-handoff-asks-reach-the-master
    InboxStore(store.redis).send(SENDER, lead, text)
