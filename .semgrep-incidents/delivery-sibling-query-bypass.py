class Unbounded:
    # ruleid: delivery-sibling-query-bypass
    def delivery_siblings(self, slug, task):
        return self.tasks(slug)


class Bounded:
    # ok: delivery-sibling-query-bypass
    def delivery_siblings(self, slug, task):
        query = urlencode({"siblings": task, "fields": ",".join(FIELDS)})
        rows = self._resource(slug, f"tasks?{query}")
        return rows


# ruleid: delivery-sibling-query-bypass
def selecting(rows, query):
    return {"data": rows}


# ok: delivery-sibling-query-bypass
def selecting(rows, query):
    rows = delivery_relations.select(rows, query["siblings"])
    return {"data": rows}


# ruleid: delivery-sibling-query-bypass
def selecting(rows, query):
    rows = unrelated.select(rows, query["siblings"])
    return {"data": rows}


# ruleid: delivery-sibling-query-bypass
def selecting(rows, query):
    ignored = delivery_relations.select(rows, query["siblings"])
    return {"data": rows}
