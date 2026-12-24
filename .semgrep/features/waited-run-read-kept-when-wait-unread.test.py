class Red:
    # ruleid: waited-run-read-kept-when-wait-unread
    def _log_waited_reads(slug, name, tool, found):
        try:
            wait = declared_wait(slug, name)
            log.append(slug, log.Row.of(WAITED_READ, "observe", who, tool, wait))
        except StoreError as error:
            print(error)


class Clean:
    # ok: waited-run-read-kept-when-wait-unread
    def _log_waited_reads(slug, name, tool, found):
        read = runs(found)
        try:
            wait = declared_wait(slug, name)
            kind, runs, why = "observe", read & waited, "covered"
        except StoreError as error:
            kind, runs, why = "fail-open", read, f"unread: {error}"
        log.append(slug, log.Row.of(WAITED_READ, kind, who, tool, why))
