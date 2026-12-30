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
            if alt.kind == "tool" and spelled(alt.value) in names:
                return True
            # ok: feature-tool-matcher-one-server-two-spellings
            if alt.kind == "mcp_server" and any(one.startswith(spelled(alt.value) + "__") for one in names):
                return True
        return False


class IndexKeyedAsWritten:
    def build_index(self, bucket, key, alt, entry):
        # ruleid: feature-tool-matcher-one-server-two-spellings
        bucket[key].setdefault(alt.value, []).append(entry)


class IndexKeyedInOneSpelling:
    def build_index(self, bucket, key, alt, entry):
        # ok: feature-tool-matcher-one-server-two-spellings
        bucket[key].setdefault(tool_matcher.spelled(alt.value), []).append(entry)
