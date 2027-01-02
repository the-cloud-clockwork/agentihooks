class SentenceCutToTheName:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST = "A row only names a document."


class SentenceWithoutWhatIsAllowed:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST: str = "A row only names a document: read it before you say what a rule holds, or do or refuse a request."


class SentenceSoftened:
    # ruleid: feature-compiled-start-says-when-to-read
    READ_FIRST = (
        "A row only names a document: better read it, then say what a rule holds, what to do or what is allowed, "
        "or do or refuse a request."
    )


class SentenceKept:
    # ok: feature-compiled-start-says-when-to-read
    READ_FIRST = (
        "A row only names a document: read it before you say what a rule holds, what to do or what is allowed, "
        "or do or refuse a request."
    )


class SentenceKeptWithType:
    # ok: feature-compiled-start-says-when-to-read
    READ_FIRST: str = (
        "A row only names a document: read it before you say what a rule holds, what to do or what is allowed, "
        "or do or refuse a request."
    )
