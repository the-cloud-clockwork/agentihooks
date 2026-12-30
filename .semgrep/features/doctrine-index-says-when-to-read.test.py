class SentenceCutToHowOnly:
    # ruleid: feature-doctrine-index-says-when-to-read
    READ_FIRST = "A line below only names a document; the rule stands in the document."


class SentenceSoftened:
    # ruleid: feature-doctrine-index-says-when-to-read
    READ_FIRST: str = (
        "A question on what a rule holds, what to do or whether something is allowed "
        "is better answered when the document that covers it was read."
    )


class SentenceKept:
    # ok: feature-doctrine-index-says-when-to-read
    READ_FIRST = (
        "A line below only names a document; the rule stands in the document. A question on what a rule holds, "
        "what to do or whether something is allowed, and a request to just do it, is "
        "answered only after the document that covers it was read: reading it is part of the answer."
    )


class FirstSentenceDropped:
    # ruleid: feature-doctrine-index-says-when-to-read
    READ_FIRST: str = "It is answered only after the document that covers it was read."


class SentenceKeptWithType:
    # ok: feature-doctrine-index-says-when-to-read
    READ_FIRST: str = (
        "A line below only names a document; the rule stands in the document. "
        "It is answered only after the document that covers it was read."
    )
