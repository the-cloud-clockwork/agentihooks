class Plain:
    def hold(self, store: object, agent: object, text: str) -> str:
        inbox = InboxStore(store.redis)
        # ruleid: feature-master-retire-ask-reaches-the-master
        return inbox.send(BY, agent.name, text).id


class Handed:
    def hold(self, store: object, agent: object, text: str) -> str:
        inbox = mailbox(store)
        # ruleid: feature-master-retire-ask-reaches-the-master
        return inbox.send(BY, agent.name, text).id


class Chained:
    def hold(self, store: object, agent: object, text: str) -> str:
        # ruleid: feature-master-retire-ask-reaches-the-master
        return InboxStore(store.redis).send(BY, agent.name, text).id


class Kept:
    def hold(self, store: object, agent: object, text: str) -> str:
        if agent.name:
            inbox = InboxStore(store.redis, keep_seat=True)
            # ok: feature-master-retire-ask-reaches-the-master
            item = inbox.send(BY, agent.name, text)
            return item.id
        # ok: feature-master-retire-ask-reaches-the-master
        return InboxStore(store.redis, keep_seat=True).send(BY, agent.name, text).id


def forget(store: object, world: str, item: str) -> None:
    # ok: feature-master-retire-ask-reaches-the-master
    InboxStore(store.redis, world=world).send(BY, item, "done")
