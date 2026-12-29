from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_artifacts, plan_packages, plan_read
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger.repository.sqlite import DATABASE, SQLiteLedgerRepository

LAYOUT = """## C.1 `hooks/mcp` layout
One module a group.

### C.1.1 Names
Short names.

```
## C.3 fenced
```
"""
CONTEXT = f"""# Plan
Intro row

## B.2, the lines on the server
One line a tool.

{LAYOUT}
## C.10 Later
Ten.

## 4. Limits
Four.

## 4.1 Size
Small.

"""
PHASE = """## Phase 1
<!-- slice: t1-1 -->
### t1.1 First
- build_server as in C.1, per sections 4 and 9

<!-- slice: t1-2 -->
### t1.2 Second
- follow 4.1 of the manifesto on Python 4
"""
PLAN = CONTEXT + PHASE
OTHER = "# Other\n\n## C.1 Other layout\nOther text.\n\n## Work\n<!-- slice: other -->\n### Other work\nDo it.\n"
WHOLE = "# 1. Plan\nEverything.\n\n## Work\nAll of it.\n"
NESTED = "# 1. Plan\nEverything.\n\n## 1.1 Why\nBecause.\n\n<!-- slice: work -->\n## Work\nAll of it.\n"
NAMED = "\nSections of this plan the task names, each printed with agentihooks plan read --section NUMBER:\n"
KNOWN = (
    "its sections:\n- B.2, the lines on the server\n- C.1 `hooks/mcp` layout\n- C.1.1 Names\n- C.10 Later\n"
    "- 4. Limits\n- 4.1 Size"
)


@pytest.fixture
def swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    texts = {"plan": PLAN, "other": OTHER, "whole": WHOLE, "nested": NESTED}
    files = {name: ledger_artifacts.store("cited", f"{name}.md", text.encode()) for name, text in texts.items()}
    url = {name: f"http://127.0.0.1:8765/artifacts/cited/{file['id']}" for name, file in files.items()}
    first = CONTEXT.count("\n") + 1
    doc: dict[str, Any] = {
        "artifacts": [{"plan": True, "file": file} for file in files.values()],
        "plans": [{"id": name, "title": name, "artifact": link} for name, link in url.items()],
        "phases": [
            {"id": "p1", "plan_ref": {"artifact": url["plan"], "lines": f"{first}-{PLAN.count(chr(10))}"}},
            {"id": "p2"},
        ],
        "tasks": [
            {"id": "first", "phase": "p1", "plan_slice": "t1-1", "plan_lines": f"{first + 1}-{first + 3}"},
            {"id": "second", "phase": "p1", "plan_slice": "t1-2", "plan_lines": f"{first + 5}-{first + 7}"},
            {
                "id": "told",
                "phase": "p1",
                "plan_slice": "t1-2",
                "plan_lines": f"{first + 5}-{first + 7}",
                "description": "Names as in C.1.1.",
            },
            {"id": "other", "phase": "p1", "plan_url": url["other"], "plan_slice": "other", "plan_lines": "7-9"},
            {"id": "whole", "phase": "p1", "plan_url": url["whole"], "plan_lines": "4-5"},
            {"id": "nested", "phase": "p1", "plan_url": url["nested"], "plan_slice": "work", "plan_lines": "7-9"},
            {"id": "loose", "plan_url": url["plan"], "title": "Follow B.2", "description": "Build it."},
            {"id": "lost", "plan_url": "https://github.com/o/r/issues/1", "description": "As in B.2."},
            {"id": "none", "phase": "p2", "description": "As in B.2."},
        ],
    }
    SQLiteLedgerRepository(tmp_path / DATABASE).import_document("cited", {**doc, "_meta": {"rev": 1}})
    return "cited"


def session(task: str) -> dict[str, str]:
    return {"AGENTIHOOKS_SWARM": "cited", "AGENTIHOOKS_SWARM_TASK": task}


def printed(capsys: pytest.CaptureFixture[str], task: str, *argv: str) -> str:
    assert plan_read.main(["read", *argv], session(task)) == 0
    return capsys.readouterr().out


def refused(task: str, *argv: str) -> object:
    with pytest.raises(SystemExit) as caught:
        plan_read.main(["read", *argv], session(task))
    return caught.value.code


@pytest.mark.feature("plan-read-section")
@pytest.mark.parametrize("number", ["C.1", "c.1", "§C.1", " C.1. "])
def test_a_section_before_the_phases_is_printed_by_its_heading_number(
    swarm: str, capsys: pytest.CaptureFixture[str], number: str
) -> None:
    assert printed(capsys, "first", "--section", number) == LAYOUT


@pytest.mark.feature("plan-read-section")
def test_a_section_ends_at_the_next_heading_of_its_level(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(capsys, "first", "--section", "4") == "## 4. Limits\nFour.\n"
    assert printed(capsys, "first", "--section", "B.2") == "## B.2, the lines on the server\nOne line a tool.\n"


@pytest.mark.feature("plan-read-section")
def test_a_task_read_names_the_sections_its_slice_cites(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    out = printed(capsys, "first")
    assert out.endswith(
        f"### t1.2 Second\n- follow 4.1 of the manifesto on Python 4\n{NAMED}- C.1 `hooks/mcp` layout\n- 4. Limits\n"
    )


@pytest.mark.feature("plan-read-section")
def test_a_task_read_names_the_sections_its_own_text_cites(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(capsys, "told").endswith(f"{NAMED}- C.1.1 Names\n")


def test_a_bare_number_or_an_uncited_slice_names_no_section(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert "Sections of this plan" not in printed(capsys, "second")


@pytest.mark.feature("plan-read-section")
def test_an_unknown_section_is_refused_with_the_names(swarm: str) -> None:
    assert refused("first", "--section", "C.3") == f"no section C.3 in this plan; {KNOWN}"
    assert refused("first", "--section", "") == f"no section  in this plan; {KNOWN}"


@pytest.mark.feature("plan-read-section")
def test_a_section_comes_from_the_plan_of_the_task(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(capsys, "other", "--section", "C.1") == "## C.1 Other layout\nOther text.\n"


@pytest.mark.feature("plan-read-section")
def test_a_task_session_reads_a_section_of_no_other_task(swarm: str) -> None:
    reason = "--section reads only the plan of this session's own task, first"
    assert refused("first", "--section", "C.1", "--task", "other") == reason
    assert refused("first", "--section", "C.1", "--slug", "elsewhere") == reason
    assert refused("first", "--section", "C.1", "--phase", "p1") == 2


@pytest.mark.feature("plan-read-section")
def test_a_session_without_a_task_names_the_task(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["read", "--slug", swarm, "--task", "first", "--section", "C.10"]
    assert plan_read.main(argv, {}) == 0
    assert capsys.readouterr().out == "## C.10 Later\nTen.\n"


@pytest.mark.feature("plan-read-section")
def test_the_whole_plan_is_not_a_section(swarm: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert refused("whole", "--section", "1") == "section 1 is the whole plan; its sections:\n- 1. Plan"
    assert printed(capsys, "nested", "--section", "1") == (
        "# 1. Plan\nEverything.\n\n## 1.1 Why\nBecause.\n"
        "\nThe section goes on with task slices from plan line 7; they are not printed here.\n"
    )


@pytest.mark.feature("plan-read-section")
def test_a_task_without_plan_lines_names_and_prints_the_sections_of_its_plan(
    swarm: str, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = "This task has no plan lines; its description is the whole spec.\n\n"
    assert printed(capsys, "loose") == f"{spec}Build it.\n{NAMED}- B.2, the lines on the server\n"
    assert printed(capsys, "loose", "--section", "4.1") == "## 4.1 Size\nSmall.\n"
    assert printed(capsys, "none") == f"{spec}As in B.2.\n"
    assert printed(capsys, "lost") == (
        f"{spec}As in B.2.\n\nThe sections this task names are not listed, its plan cannot be read: "
        "plan artifact must name a stored ledger artifact\n"
    )


def test_a_task_without_a_plan_has_no_section(swarm: str) -> None:
    assert refused("none", "--section", "B.2") == "task none has no plan"


@pytest.mark.feature("plan-read-section")
def test_a_packaged_plan_names_the_sections_its_slice_cites(monkeypatch: pytest.MonkeyPatch) -> None:
    source = (
        "## 1. One\n## 2. Two\n## 3. Three\n## 6. Image\n### 6.1 Duty\nRun.\n## 9. Packages\n"
        "<!-- slice: SV2-CTL-04 -->\n### Assigned\nSee section 6.1.\n"
    )
    monkeypatch.setattr(plan_packages, "text", lambda: source)
    task = {
        "id": "assigned",
        "plan_slice": "SV2-CTL-04",
        "plan_lines": "8-10",
        "plan_url": "https://github.com/o/r/issues/2",
        "phase": "p9",
    }
    doc: dict[str, Any] = {"phases": [{"id": "p9"}], "tasks": [task]}
    assert plan_read.read(doc, "package", "assigned", None).endswith(f"See section 6.1.\n{NAMED}- 6.1 Duty\n")


def test_a_plan_without_numbers_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.plans import sections

    with pytest.raises(ValueError, match="^no section C.1 in this plan; it has no numbered sections$"):
        sections.text("# Plan\n## Work\n", "C.1")


@pytest.mark.feature("plan-read-section")
@pytest.mark.parametrize(
    "source",
    [
        "# Plan\n## 1. Work\nEverything.\n",
        "# Plan\n## 1. First\nFirst half.\n## 1. Second\nSecond half.\n",
    ],
)
def test_a_title_or_repeated_number_cannot_hide_a_whole_plan(source: str) -> None:
    from scripts.plans import sections

    with pytest.raises(ValueError, match="^section 1 is the whole plan;"):
        sections.text(source, "1")


@pytest.mark.feature("plan-read-section")
def test_section_symbol_citations_name_the_own_plan_section() -> None:
    from scripts.plans import sections

    assert sections.names(PLAN, "See §4.1.") == f"{NAMED}- 4.1 Size\n"
    assert sections.names(PLAN, "See sections 4 and 4.1.") == f"{NAMED}- 4. Limits\n- 4.1 Size\n"
