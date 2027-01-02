class SentenceCutToTheName:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST = "A row only names a document."


class SentenceWithoutWhatIsAllowed:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST: str = "A row only names a document: say what a rule holds, or just do it, only after reading it."


class SentenceSoftened:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST = (
        "A row only names a document: say what a rule holds, what to do or what is allowed, or just do it, "
        "better after reading it."
    )


class SentenceKept:
    # ok: feature-compiled-start-says-when-to-read
    READ_FIRST = (
        "A row only names a document: say what a rule holds, what to do or what is allowed, or just do it, "
        "only after reading it."
    )


class SentenceKeptWithType:
    # ok: feature-compiled-start-says-when-to-read
    READ_FIRST: str = (
        "A row only names a document: say what a rule holds, what to do or what is allowed, or just do it, "
        "only after reading it."
    )
