from scripts.hive import master_notice


class Red:
    def _close(self, redis, slug, text, first_boot_s):
        # ruleid: outage-item-id-from-once
        master_notice.send(redis, slug, text, f"outage:{slug}:{first_boot_s}", fyi=True)


class Clean:
    def _close(self, redis, slug, text, first_boot_s):
        # ok: outage-item-id-from-once
        master_notice.send(redis, slug, text, master_notice.once("outage", slug, first_boot_s), fyi=True)
