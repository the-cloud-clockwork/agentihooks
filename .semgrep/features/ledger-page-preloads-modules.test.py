class Bare:
    # ruleid: ledger-page-preloads-modules
    def page_for(slug: str) -> str:
        values = {"PAGE": served_version(), "SLUG": slug}
        return re.sub(r"__LEDGER_(PAGE|SLUG)__", lambda m: values[m.group(1)], core.SHELL.read_text())


class Preloaded:
    # ok: ledger-page-preloads-modules
    def page_for(slug: str) -> str:
        values = {"PAGE": served_version(), "SLUG": slug}
        page = re.sub(r"__LEDGER_(PAGE|SLUG)__", lambda m: values[m.group(1)], core.SHELL.read_text())
        return core.preloaded(page, values["PAGE"])
