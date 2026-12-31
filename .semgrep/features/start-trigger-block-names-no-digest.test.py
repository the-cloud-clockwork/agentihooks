class DigestInTheStart:
    def trigger_text(rows):
        return "\n".join(
            # ruleid: feature-start-trigger-block-names-no-digest
            f"- {', '.join(triggers)}: {doc_id}" + (f" — {digest}" if digest else "")
            for doc_id, triggers, digest in rows
            if triggers
        )


class MatchersAndDocumentOnly:
    def trigger_text(rows):
        return "\n".join(
            # ok: feature-start-trigger-block-names-no-digest
            f"- {', '.join(triggers)}: {doc_id}"
            for doc_id, triggers, _ in rows
            if triggers
        )
