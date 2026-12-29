class EveryLineCut:
    def index_text(rows, home, commands=False):
        lines = []
        for doc_id, description in rows:
            # ruleid: feature-doctrine-index-line-carries-the-whole-title
            label = description if commands else _summary(description)
            lines.append(f"- {doc_id} — {label or doc_id}")
        return "\n".join(lines)


class LabelCutsEveryLine:
    def _label(doc_id, description):
        # ruleid: feature-doctrine-index-line-carries-the-whole-title
        return _summary(description)


class LabelSlicesEveryLine:
    def _label(doc_id, description):
        # ruleid: feature-doctrine-index-line-carries-the-whole-title
        return description[:SUMMARY]


class CutUnderAnotherName:
    def index_text(rows, home, commands=False):
        # ruleid: feature-doctrine-index-line-carries-the-whole-title
        cut = _summary
        return "\n".join(f"- {doc_id} — {cut(description)}" for doc_id, description in rows)


class DocumentLinesWhole:
    def _label(doc_id, description):
        whole = " ".join(description.split())
        # ok: feature-doctrine-index-line-carries-the-whole-title
        return _summary(whole) if doc_id.startswith("skill/") else whole

    def index_text(rows, home, commands=False):
        lines = []
        for doc_id, description in rows:
            # ok: feature-doctrine-index-line-carries-the-whole-title
            label = description if commands else _label(doc_id, description)
            lines.append(f"- {doc_id} — {label or doc_id}")
        return "\n".join(lines)
