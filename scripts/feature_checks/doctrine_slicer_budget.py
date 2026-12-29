from hooks.doctrine import budget, slicer

PARENT = "## 3 Branches\r\nParent.\r\n"
CHILD = "### 3.1 Worktrees\r\nKeep 😀.\r\n### Forbidden\r\nNo live edits.\r\n"
SAMPLE = (
    "---\r\nroles: [engineer]\r\n---\r\n" + PARENT + CHILD + "### 3.1.1 Nested\r\nGrandchild.\r\n## 4 Done\r\nNext.\r\n"
)


def read() -> bool:
    chosen = slicer.slice(SAMPLE, "3", 1)
    overflow = budget.measure("section", "😀" * 4_000 + "x")
    return (
        [part.number for part in slicer.sections(SAMPLE)] == ["3", "3.1", "3.1.1", "4"]
        and chosen == PARENT + CHILD
        and slicer.slice(SAMPLE, "3", 0) == PARENT
        and slicer.slice(SAMPLE, "3.1", 0) == CHILD
        and budget.measure("section", chosen) is None
        and budget.measure("section", "😀" * 4_000) is None
        and overflow is not None
        and (overflow.actual, overflow.limit) == (8_001, 8_000)
    )
