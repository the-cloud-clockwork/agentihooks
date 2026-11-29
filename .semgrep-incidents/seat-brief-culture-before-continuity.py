from scripts.seat_brief.sources import Brief


def culture_first(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ruleid: seat-brief-culture-before-continuity
    for index, text in enumerate((brief.culture, brief.handoff, brief.recap)):
        parts[index] = text
    return parts


def continuity_first(brief: Brief) -> list[str]:
    parts = [""] * 3
    # ok: seat-brief-culture-before-continuity
    for index, text in ((1, brief.handoff), (2, brief.recap), (0, brief.culture)):
        parts[index] = text
    return parts
