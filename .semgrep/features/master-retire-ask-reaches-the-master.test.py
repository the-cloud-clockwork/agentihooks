class Plain:
    def hold(self, store: object, agent: object, text: str) -> str:
        # ruleid: feature-master-retire-ask-reaches-the-master
        inbox = InboxStore(store.redis)
        return inbox.send(BY, agent.name, text).id


class Kept:
    def hold(self, store: object, agent: object, text: str) -> str:
        # ok: feature-master-retire-ask-reaches-the-master
        inbox = InboxStore(store.redis, keep_seat=True)
        return inbox.send(BY, agent.name, text).id


def forget(store: object, world: str, item: str) -> None:
    # ok: feature-master-retire-ask-reaches-the-master
    InboxStore(store.redis, world=world).close(item, BY, "done")
