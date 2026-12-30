class ComparedAsWritten:
    def matches(self, name, names):
        for alt in self.alternatives:
            # ruleid: feature-tool-matcher-one-server-two-spellings
            if alt.kind == "tool" and alt.value in names:
                return True
            # ruleid: feature-tool-matcher-one-server-two-spellings
            if alt.kind == "mcp_server" and any(one.startswith(alt.value + "__") for one in names):
                return True
        return False


class ComparedInOneSpelling:
    def matches(self, name, names):
        for alt in self.alternatives:
            # ok: feature-tool-matcher-one-server-two-spellings
            if alt.kind == "tool" and _spelled(alt.value) in names:
                return True
            # ok: feature-tool-matcher-one-server-two-spellings
            if alt.kind == "mcp_server" and any(one.startswith(_spelled(alt.value) + "__") for one in names):
                return True
        return False
