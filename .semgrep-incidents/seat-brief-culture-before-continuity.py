from scripts.seat_brief import Part
from scripts.seat_brief.sources import Brief


def culture_first_parts(brief: Brief) -> tuple[Part, ...]:
    # ruleid: seat-brief-culture-before-continuity
    return (
        Part("Culture", brief.culture.strip(), brief.reads.culture),
        Part("Handoff", brief.handoff.strip(), brief.reads.handoff),
    )


def continuity_first_parts(brief: Brief) -> tuple[Part, ...]:
    # ok: seat-brief-culture-before-continuity
    return (
        Part("Handoff", brief.handoff.strip(), brief.reads.handoff),
        Part("Latest recap", brief.recap.strip(), brief.reads.recap),
        Part("Culture", brief.culture.strip(), brief.reads.culture),
    )


def culture_first(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ruleid: seat-brief-culture-before-continuity
    for index, text in enumerate((brief.culture, brief.handoff, brief.recap)):
        parts[index] = text
    return parts


def culture_first_by_index(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ruleid: seat-brief-culture-before-continuity
    for index, text in ((0, brief.culture), (1, brief.handoff), (2, brief.recap)):
        parts[index] = text
    return parts


def culture_first_zipped(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ruleid: seat-brief-culture-before-continuity
    for index, text in zip(range(3), (brief.culture, brief.handoff, brief.recap)):
        parts[index] = text
    return parts


def continuity_first(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ok: seat-brief-culture-before-continuity
    for index, text in ((1, brief.handoff), (2, brief.recap), (0, brief.culture)):
        parts[index] = text
    return parts


def continuity_first_zipped(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ok: seat-brief-culture-before-continuity
    for index, text in zip((1, 2, 0), (brief.handoff, brief.recap, brief.culture)):
        parts[index] = text
    return parts
