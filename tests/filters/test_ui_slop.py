import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks import classifier
from hooks.context import conditions, profile_chain
from hooks.filters import runner, schema
from hooks.filters.finders import string_literals

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NAME = "pre-edit+write+multiedit-ui_slop.filter.yaml"
PACKAGE = ROOT / "profiles/package/conditions" / NAME
PROJECT = ROOT / ".agentihooks/conditions/pre-edit+write+multiedit-ledger_ui.filter.yaml"
REAL_LAYERS = conditions.layer_dirs
INTENT = (
    "User-facing text states the value or state its label names. "
    "It never explains why, how it was computed, or adds detail nobody asked for."
)
TAIL = "reason += f\"; Claude has {placeable['claude']} free seats and Codex has {placeable['codex']} free seats\""
CLEAN = 'label = "changed 9m ago"'
ORDERS_PANEL = """import { $, h } from "./dom.js";
import { readOrders } from "./api.js";

let loading = false;
let pending = false;

export function mountOrders() {
  const box = h("details", { id: "orders-box", class: "sources-box fold", open: true },
    h("summary", { text: "Operator orders " }, h("span", { id: "orders-count", class: "count" })),
    h("ul", { id: "orders" }),
    h("p", { id: "orders-status", class: "desc", role: "status", text: "Loading operator orders…" }));
  $("sec-priorities").before(h("section", { id: "sec-orders", "data-outline": "orders" }, box));
}

function orderRow(order) {
  return h("li", { class: "item" },
    h("div", { class: "item-title", text: order.title }),
    order.quote ? h("div", { class: "his-words" }, h("blockquote", { text: order.quote })) : null,
    h("div", { class: "task-meta" },
      h("span", { text: `${order.claimable} claimable` }),
      h("span", { text: `${order.busy} busy` }),
      h("span", { text: `${order.done.length} done` })));
}

export async function loadOrders() {
  if (loading) { pending = true; return; }
  loading = true;
  try {
    const resp = await readOrders();
    if (!resp.ok) throw new Error();
    const { data } = await resp.json();
    $("orders").replaceChildren(...(data.length ? data.map(orderRow)
      : [h("li", { class: "empty", text: "No open operator orders." })]));
    $("orders-count").textContent = `· ${data.length} open`;
    $("orders-status").textContent = "";
  } catch {
    $("orders-status").textContent = "Operator orders unavailable.";
  } finally {
    loading = false;
    if (pending) { pending = false; loadOrders(); }
  }
}
"""
DENIED = {"data-outline", "orders", "item", "span", "orders-count"}


@pytest.fixture
def shipped_filters(filters_dir, project_filters, monkeypatch):
    monkeypatch.setattr(conditions, "layer_dirs", REAL_LAYERS)
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", ROOT / "profiles")
    monkeypatch.setattr(conditions, "repo_root", lambda cwd=None: ROOT)
    monkeypatch.setattr(conditions, "directory_trust", lambda root, state: (True, "test"))


def _edit(text, path="scripts/swarm/capacity.py", tool="Edit"):
    value = {"file_path": str(ROOT / path)}
    if tool == "Write":
        value["content"] = text
    elif tool == "MultiEdit":
        value["edits"] = [{"old_string": "", "new_string": text}]
    else:
        value.update(old_string="", new_string=text)
    return {"session_id": "ui-slop-replay", "tool_name": tool, "tool_input": value, "cwd": str(ROOT)}


def test_shipped_filters_have_the_requested_contract() -> None:
    for path in (PACKAGE, PROJECT):
        spec = schema.load(path)
        assert spec.intent == INTENT if path == PACKAGE else spec.intent.startswith(INTENT)
        assert spec.mode == "both"
        assert spec.action == "send-back"
        assert [finder.script for finder in spec.finders] == ["string_literals", "explanation_tail"]


@pytest.mark.feature("ledger-log-module-filter-scope")
def test_ledger_filter_leaves_out_only_the_store_modules_by_path() -> None:
    spec = schema.load(PROJECT)
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "scripts/swarm_ledger"], check=True, capture_output=True, text=True
    )
    tracked = [name for name in listed.stdout.split("\0") if name]
    module = "scripts/swarm_ledger/api/diagnostics.py"
    folder = "scripts/swarm_ledger/repository/"
    left_out = {module, f"{folder}rows.py", f"{folder}new/x.py"}
    near = {
        "scripts/swarm_ledger/repository.py",
        "scripts/swarm_ledger/repositories/x.py",
        "scripts/swarm_ledger/api.py",
    }
    for name in {*tracked, *left_out, *near}:
        covered = name != module and not name.startswith(folder)
        for path in (name, str(ROOT / name)):
            assert runner._applies(spec, {"file_path": path}) == covered, path


def test_capacity_tail_edit_is_sent_back(shipped_filters, stub):
    fake = stub()
    effect = conditions.pre_effect(_edit(TAIL))
    assert effect is not None and effect.block
    assert "; Claude has" in effect.block
    assert len(fake.calls) == 1
    assert fake.calls[0]["state"]["intent"] == schema.load(PROJECT).intent


def test_changed_age_edit_passes(shipped_filters, stub):
    fake = stub(yes=False)
    effect = conditions.pre_effect(_edit(CLEAN))
    assert effect is not None and not effect.block
    assert len(fake.calls) == 1


@pytest.mark.parametrize("text", [TAIL, CLEAN])
def test_classifier_outage_passes_both_edits(shipped_filters, stub, text):
    fake = stub(error=classifier.ClassifierError("classifier down"))
    effect = conditions.pre_effect(_edit(text))
    assert effect is not None and not effect.block
    assert len(fake.calls) == 1


@pytest.mark.parametrize("suffix", ["html", "htm", "jsx", "tsx", "vue", "svelte"])
@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
def test_package_filter_catches_front_end_text(shipped_filters, stub, suffix, tool):
    fake = stub()
    effect = conditions.pre_effect(
        _edit('label = "value; because quota is available"', f"frontend/card.{suffix}", tool)
    )
    assert effect is not None and effect.block
    assert len(fake.calls) == 1


@pytest.mark.parametrize("folder", ["components", "pages", "ui"])
@pytest.mark.parametrize("suffix", ["js", "ts"])
def test_package_filter_covers_ui_script_folders(shipped_filters, stub, folder, suffix):
    fake = stub()
    effect = conditions.pre_effect(
        _edit('label = "value; because quota is available"', f"web/{folder}/nested/card.{suffix}")
    )
    assert effect is not None and effect.block
    assert len(fake.calls) == 1


@pytest.mark.parametrize("path", ["scripts/swarm_ledger/page.js", "scripts/swarm_ledger/static/page.ts"])
def test_project_filter_covers_ledger_producers(shipped_filters, stub, path):
    fake = stub()
    effect = conditions.pre_effect(_edit('label = "value; because quota is available"', path))
    assert effect is not None and effect.block
    assert len(fake.calls) == 1


WORDLESS = {
    "middle dot": " · ",
    "bar": " | ",
    "semicolon": "; ",
    "three dots": "... ",
    "ellipsis": " …",
    "escaped middle dot": r" \u00b7 ",
    "braced escape": r" \u{00b7} ",
    "long escape": r" \U0001F680 ",
    "short escape": r" \xb7 ",
    "named escape": r" \N{MIDDLE DOT} ",
    "selector": "* > *",
    "number": "0 0 24 24",
    "format string": "{row['id']} · {row.total + 1:.2f}",
    "template": "${order.id} / ${orders[0].count}",
    "entity": "&nbsp; &middot; &nbsp;",
}
WORDED = {
    "changed age": "changed 9m ago",
    "explanation": "value; because quota is available",
    "free seats": "; Claude has {placeable['claude']} free seats",
    "short word": "OK .",
    "spanish": "¿Qué pasó?  ",
    "japanese": "保存 しました",
    "escaped japanese": r"\u4fdd\u5b58 \u3057\u307e\u3057\u305f",
    "braced japanese": r"\u{4fdd}\u{5b58} ",
    "arabic": "تم الحفظ",
    "entity letters": "&eacute;t&eacute; ",
    "word beside a placeholder": "${count} claimable",
    "words inside a placeholder": "${ready ? 'Ready' : 'Down'} · ",
    "prose in braces": "{all seats are free} ",
}


def _page_edit(kind: str, text: str, tool: str) -> dict[str, Any]:
    source, path = {
        "text node": (f"<span>{text}</span>", "frontend/card.tsx"),
        "web literal": (f'const label = "{text}";', "frontend/card.tsx"),
        "python literal": (f'label = "{text}"', "scripts/swarm_ledger/page.py"),
    }[kind]
    return _edit(source, path, tool)


@pytest.mark.feature("page-text-filter-wordless-literals")
@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
@pytest.mark.parametrize("kind", ["text node", "web literal", "python literal"])
@pytest.mark.parametrize("name", WORDLESS)
def test_a_literal_without_a_word_is_never_graded(
    shipped_filters: None, stub: Any, name: str, kind: str, tool: str
) -> None:
    fake = stub()
    effect = conditions.pre_effect(_page_edit(kind, WORDLESS[name], tool))
    assert effect is not None and not effect.block
    assert fake.calls == []


@pytest.mark.feature("page-text-filter-wordless-literals")
@pytest.mark.parametrize("kind", ["text node", "web literal", "python literal"])
@pytest.mark.parametrize("name", WORDED)
def test_a_literal_a_person_reads_is_still_sent_back(shipped_filters: None, stub: Any, name: str, kind: str) -> None:
    stub()
    effect = conditions.pre_effect(_page_edit(kind, WORDED[name], "Edit"))
    assert effect is not None and effect.block
    assert WORDED[name] in effect.block


@pytest.mark.feature("filter-answer-per-file")
@pytest.mark.parametrize("exempt_first", [True, False])
def test_the_same_text_in_a_page_module_never_takes_the_answer_of_another_module(
    shipped_filters: None, monkeypatch: pytest.MonkeyPatch, exempt_first: bool
) -> None:
    exempt = str(ROOT / "scripts/swarm_ledger/lock_timing.py")
    page = str(ROOT / "scripts/swarm_ledger/page.py")
    asked: list[str] = []

    def judge(state: dict[str, Any], questions: dict[str, Any], **kwargs: Any) -> classifier.DecisionResult:
        asked.append(state["path"])
        noul = 0.95 if state["path"] == page else 0.1
        answers = {name: classifier.Answer(type="noul", noul=noul) for name in questions}
        return classifier.DecisionResult(answers=answers, source="stub")

    monkeypatch.setattr("hooks.classifier.decide", judge)
    order = (exempt, page) if exempt_first else (page, exempt)
    for path in order * 2:
        effect = conditions.pre_effect(_edit(TAIL, path, "Write"))
        assert effect is not None
        assert bool(effect.block) == (path == page)
    assert asked == list(order)


@pytest.mark.feature("ledger-log-module-filter-scope")
def test_ledger_filter_exempts_only_the_named_log_collector() -> None:
    intent = schema.load(PROJECT).intent
    assert "scripts/swarm_ledger/lock_timing.py" in intent
    assert "scripts/swarm_ledger/*" not in intent
    assert "scripts/swarm_ledger/**" not in intent


@pytest.mark.feature("ledger-log-module-filter-scope")
@pytest.mark.parametrize("collector_first", [True, False])
def test_identical_page_text_never_reuses_the_log_collectors_filter_answer(
    shipped_filters: None, monkeypatch: pytest.MonkeyPatch, collector_first: bool
) -> None:
    collector = str(ROOT / "scripts/swarm_ledger/lock_timing.py")
    page = str(ROOT / "scripts/swarm_ledger/page.py")
    source = 'record = {"cpu_ms": 1200}'
    asked: list[str] = []

    def judge(state: dict[str, Any], questions: dict[str, Any], **kwargs: Any) -> classifier.DecisionResult:
        asked.append(state["path"])
        exempt = state["path"] == collector and "scripts/swarm_ledger/lock_timing.py" in state["intent"]
        answers = {name: classifier.Answer(type="noul", noul=0.1 if exempt else 0.95) for name in questions}
        return classifier.DecisionResult(answers=answers, source="stub")

    monkeypatch.setattr("hooks.classifier.decide", judge)
    order = (collector, page) if collector_first else (page, collector)
    for path in order:
        effect = conditions.pre_effect(_edit(source, path, "Write"))
        assert effect is not None
        assert bool(effect.block) == (path == page)
    assert asked == list(order)


@pytest.mark.feature("filter-web-single-token-literals")
def test_saved_orders_panel_passes_the_ledger_filter_when_its_identifiers_score_above_the_threshold(
    shipped_filters: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def judge(state: dict[str, Any], questions: dict[str, Any], **kwargs: Any) -> classifier.DecisionResult:
        answers: dict[str, classifier.Answer] = {}
        for name, question in questions.items():
            finding = question.instructions.split("\nFinding: ", 1)[1].split("\nReason: ", 1)[0]
            asked.append(finding)
            answers[name] = classifier.Answer(type="noul", noul=0.62 if finding in DENIED else 0.12)
        return classifier.DecisionResult(answers=answers, source="stub")

    monkeypatch.setattr("hooks.classifier.decide", judge)
    effect = conditions.pre_effect(_edit(ORDERS_PANEL, "scripts/swarm_ledger/static/js/orders.js", "Write"))
    assert effect is not None and not effect.block
    assert asked and DENIED.isdisjoint(asked)


@pytest.mark.parametrize("path", ["scripts/swarm/other.py", "web/server.js", "scripts/swarm_ledger_other/page.py"])
def test_unrelated_sources_pass_without_classifying(shipped_filters, stub, path):
    fake = stub()
    effect = conditions.pre_effect(_edit(TAIL, path))
    assert effect is not None and not effect.block
    assert fake.calls == []


@pytest.mark.parametrize("source", ["bundle", "profile", "runtime", "directory"])
def test_package_conditions_are_lowest_precedence(tmp_path, monkeypatch, source):
    monkeypatch.setattr(conditions, "layer_dirs", REAL_LAYERS)
    builtin = tmp_path / "profiles"
    package = builtin / "package/conditions"
    package.mkdir(parents=True)
    (package / NAME).write_text("mode: finders\n")
    bundle = tmp_path / "bundle"
    profile = bundle / "profiles/default"
    profile.mkdir(parents=True)
    runtime = tmp_path / "runtime"
    repo = tmp_path / "repo"
    directories = {
        "bundle": bundle / ".claude/conditions",
        "profile": profile / ".claude/conditions",
        "runtime": runtime,
        "directory": repo / ".agentihooks/conditions",
    }
    override = directories[source]
    override.mkdir(parents=True, exist_ok=True)
    (override / NAME).write_text("mode: classifier\n")
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", builtin)
    monkeypatch.setattr(conditions, "runtime_dir", lambda: runtime)
    monkeypatch.setattr(conditions, "repo_root", lambda cwd=None: repo)
    state = {"bundle": {"path": str(bundle)}, "targets": {"global": {"claude": {"profile": "default"}}}}
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    layers, _ = conditions.layer_dirs(state, repo)
    assert layers == [
        ("package", package),
        ("bundle", directories["bundle"]),
        ("profile:default", directories["profile"]),
        ("runtime", runtime),
        ("directory", directories["directory"]),
    ]
    entries, invalid = conditions.scan_layers(layers)
    assert invalid == []
    assert len(entries) == 1
    assert entries[0]["path"] == str(override / NAME)


def test_htm_literals_are_found():
    text = '<span title="value; because quota is available">changed 9m ago</span>'
    findings = string_literals.find(text, "card.htm", "Edit")
    assert [item["text"] for item in findings] == ["value; because quota is available", "changed 9m ago"]
    assert all(text[item["start"] : item["end"]] == item["text"] for item in findings)


def test_old_condition_cache_discovers_the_package_filter(shipped_filters, tmp_path, monkeypatch):
    import json

    cache = tmp_path / "conditions-index.json"
    old_layers, probed = conditions.layer_dirs(profile_chain.read_state(), ROOT)
    cache.write_text(
        json.dumps(
            {
                "version": 1,
                "state": conditions._sig(profile_chain.state_path()),
                "probed": [[str(path), path.is_dir()] for path in probed],
                "dirs": [[str(path), conditions._sig(path)] for source, path in old_layers if source != "package"],
                "index": conditions.build_index([]),
            }
        )
    )
    monkeypatch.setattr(conditions, "_cache_path", lambda root=None: cache)
    entries = conditions.matching("pre", "Edit", {}, cwd=ROOT)
    assert any(entry["path"] == str(PACKAGE) for entry in entries)


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
@pytest.mark.parametrize(
    "text, context",
    [
        (TAIL, TAIL),
        (f"unrelated = 1\n{TAIL}\nunrelated = 2", TAIL),
        ('reason = """value;\nextra explanation"""\nother = 1', 'reason = """value;\nextra explanation"""'),
    ],
)
def test_finding_questions_include_the_enclosing_source(shipped_filters, stub, tool, text, context):
    fake = stub()
    conditions.pre_effect(_edit(text, tool=tool))
    questions = fake.calls[0]["questions"].values()
    assert any(f"Context: {context}" in question.instructions for question in questions)
    assert all(question.instructions.rsplit("\nContext: ", 1)[1] == context for question in questions)
