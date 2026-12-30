class FrontMatterComesBack:
    def plan(disclosure, layers, home):
        docs, placed = catalogue(layers)
        # ruleid: feature-profile-disclosure-rule-without-front-matter
        start = [f"<!-- doctrine: {doc.id} -->\n{doc.text.strip()}" for doc in docs if placed[doc.id] == "start"]
        return start


class EveryDocumentThroughPlaced:
    def plan(disclosure, layers, home):
        docs, placed = catalogue(layers)
        bare = set(disclosure.bare)
        # ok: feature-profile-disclosure-rule-without-front-matter
        start = [f"<!-- doctrine: {doc.id} -->\n{_placed(doc, bare)}" for doc in docs if placed[doc.id] == "start"]
        return start
