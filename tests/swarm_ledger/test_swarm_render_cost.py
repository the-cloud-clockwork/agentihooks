from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser

from tests.swarm_ledger.test_context_page import FIXTURE, answer, item
from tests.swarm_ledger.test_context_page import payload as context_payload
from tests.swarm_ledger.test_hives_panel import HivesPage
from tests.swarm_ledger.test_hives_panel import hives_page as hives_page
from tests.swarm_ledger.test_swarm_layout import NOW_MS, status
from tests.swarm_ledger.test_swarm_layout import browser as browser
from tests.swarm_ledger.test_swarm_layout import open_page as open_page


@pytest.mark.parametrize("populated", [False, True])
@pytest.mark.feature("ledger-swarm-render-cost")
def test_identical_status_preserves_every_swarm_descendant(open_page: Callable[..., Any], populated: bool) -> None:
    payload = status()
    if populated:
        payload.update(
            doctor={"slug": "rig-doctor", "state": "running", "last_check": NOW_MS - 60_000, "findings": 1},
            findings=[
                {
                    "kind": "stale claim",
                    "subject": "eng-58",
                    "evidence": ["claim", "nudged"],
                    "last_outcome": "waiting",
                    "rows_total": 1,
                    "rows": [
                        {"at": NOW_MS, "kind": "progress", "target": "pb10", "text": "working", "required": "task"}
                    ],
                }
            ],
            handoffs=[
                {
                    "seat": "eng-1@rig",
                    "at": NOW_MS,
                    "reason": "recycle",
                    "continuity": "confirmed",
                    "binding": "live",
                    "successor": "eng-2",
                    "awaiting": "",
                }
            ],
            context={
                "cards": [
                    {
                        "task": "pb10",
                        "brain": "swarm",
                        "purpose": "implement",
                        "receipt": "receipt",
                        "receipt_state": "fresh",
                        "delivery": ["delivered"],
                        "items": [],
                        "omitted": 0,
                    }
                ]
            },
        )
    page = open_page(payload, width=1920)
    page.tab.wait_for_function("document.getElementById('hives-count').textContent === '—'")
    result = page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm } = await import(new URL("swarm.js", main));
          const roots = [document.getElementById('swarm'), document.getElementById('tab-swarm')];
          const input = document.getElementById('cap-eng');
          input.focus(); input.setSelectionRange(0, 1);
          const nodes = roots.flatMap((root) => [...root.querySelectorAll('*')]);
          const mutations = [];
          const observer = new MutationObserver((records) => mutations.push(...records.map((r) => r.target.id || r.target.className)));
          for (const root of roots) observer.observe(root, { childList: true, subtree: true });
          for (let i = 0; i < 3; i++) receiveSwarm(structuredClone(payload));
          await Promise.resolve();
          observer.disconnect();
          return { mutations, retained: nodes.every((node) => node.isConnected),
            focus: document.activeElement === input, selection: [input.selectionStart, input.selectionEnd] };
        }""",
        payload,
    )
    assert result == {"mutations": [], "retained": True, "focus": True, "selection": [0, 1]}


@pytest.mark.feature("ledger-swarm-render-cost")
def test_header_state_name_and_attention_still_follow_status(open_page: Callable[..., Any]) -> None:
    page = open_page(status(), width=1920)
    result = page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm, renderSwarm } = await import(new URL("swarm.js", main));
          const view = () => ({
            state: document.getElementById('swarm-state').textContent,
            tabState: document.querySelector('#tab-swarm .sw-state').textContent,
            name: document.getElementById('swarm-name').textContent,
            tick: document.getElementById('swarm-tick').textContent,
            attention: !!document.querySelector('#tab-swarm .attention-dot')
          });
          const independent = structuredClone(payload);
          const attentionFrames = [];
          for (const blocked of [0, 1, 0]) {
            independent.tasks.blocked = blocked;
            receiveSwarm(independent);
            attentionFrames.push(view());
          }
          independent.findings = [{kind: 'stale claim', subject: 'eng-58', evidence: []}];
          receiveSwarm(independent);
          attentionFrames.push(view());
          independent.findings = [];
          receiveSwarm(independent);
          attentionFrames.push(view());
          const tab = document.getElementById('tab-swarm');
          const label = tab.firstChild;
          const badge = tab.querySelector('.sw-state');
          independent.config.name = 'name changed alone';
          receiveSwarm(independent);
          const renamed = view();
          const retained = {label: tab.firstChild === label, badge: tab.querySelector('.sw-state') === badge};
          const changed = structuredClone(payload);
          changed.config.state = 'paused';
          changed.config.name = 'renamed swarm';
          changed.tasks.blocked = 0;
          changed.last_tick = 0;
          receiveSwarm(changed);
          const paused = view();
          changed.config.state = 'running';
          changed.findings = [{kind: 'stale claim', subject: 'eng-58', evidence: []}];
          receiveSwarm(changed);
          const finding = view();
          receiveSwarm(null);
          const lost = view();
          renderSwarm(null);
          const unavailable = view();
          receiveSwarm(structuredClone(payload));
          return {attentionFrames, renamed, retained, paused, finding, lost, unavailable, recovered: view()};
        }""",
        page.payload,
    )
    assert result["attentionFrames"] == [
        {**result["recovered"], "attention": attention} for attention in [False, True, False, True, False]
    ]
    assert result["renamed"] == {**result["recovered"], "name": "name changed alone", "attention": False}
    assert result["retained"] == {"label": True, "badge": True}
    assert result["paused"] == {
        "state": "paused",
        "tabState": "paused",
        "name": "renamed swarm",
        "tick": "tick not recorded",
        "attention": False,
    }
    assert result["finding"] == {**result["paused"], "state": "running", "tabState": "running", "attention": True}
    assert result["lost"] == result["finding"]
    assert result["unavailable"]["state"] == result["unavailable"]["tabState"] == "unavailable"
    assert result["unavailable"]["tick"] == ""
    assert result["unavailable"]["attention"] is False
    assert result["recovered"] == {
        "state": "running",
        "tabState": "running",
        "name": "swarm@a1b2c3",
        "tick": "tick 12s ago",
        "attention": True,
    }


@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("tick_kind", ["completed", "activity", "missing"])
@pytest.mark.feature("ledger-swarm-render-cost")
def test_tick_age_preserves_header_nodes(open_page: Callable[..., Any], hidden: bool, tick_kind: str) -> None:
    payload = status()
    if tick_kind == "activity":
        payload["last_tick_activity"] = NOW_MS - 2_000
    elif tick_kind == "missing":
        payload["last_tick"] = 0
    page = open_page(payload, width=1920)
    if hidden:
        page.tab.locator("#tab-ledger").click()
    result = page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm } = await import(new URL("swarm.js", main));
          const tab = document.getElementById('tab-swarm');
          const state = document.getElementById('swarm-state');
          const name = document.getElementById('swarm-name');
          const tick = document.getElementById('swarm-tick');
          const nodes = {label: tab.firstChild, badge: tab.querySelector('.sw-state'),
            attention: tab.querySelector('.attention-dot'), state: state.firstChild,
            name: name.firstChild, tick: tick.firstChild};
          const observer = new MutationObserver(() => {});
          for (const root of [tab, state, name, tick]) {
            observer.observe(root, {childList: true, characterData: true, subtree: true});
          }
          const records = () => observer.takeRecords().map((r) =>
            `${r.type}:${r.target === nodes.tick ? 'tick' : r.target.id || r.target.nodeName}`);
          const now = Date.now();
          Date.now = () => now + 1000;
          receiveSwarm(structuredClone(payload));
          const aged = records();
          const retained = Object.fromEntries(Object.entries(nodes).map(([key, node]) =>
            [key, node.isConnected]));
          const age = tick.textContent;
          Date.now = () => now + 1100;
          receiveSwarm(structuredClone(payload));
          const same = records();
          observer.disconnect();
          return {retained, age, aged, same};
        }""",
        page.payload,
    )
    assert result["retained"] == dict.fromkeys(["label", "badge", "attention", "state", "name", "tick"], True)
    expected = {
        "completed": "tick 13s ago",
        "activity": "tick activity 3s ago · completed 13s ago",
        "missing": "tick not recorded",
    }
    assert result["age"] == expected[tick_kind]
    assert result["aged"] == ([] if tick_kind == "missing" else ["characterData:tick"])
    assert result["same"] == []
    if not hidden and tick_kind == "completed":
        output = Path("test-results")
        output.mkdir(exist_ok=True)
        page.tab.set_viewport_size({"width": 1920, "height": 1080})
        page.tab.screenshot(path=str(output / "swarm-header-tick-1920.png"))


@pytest.mark.feature("ledger-swarm-render-cost")
def test_changed_quota_and_displayed_time_invalidate_only_affected_rows(
    open_page: Callable[..., Any],
) -> None:
    page = open_page(status(), width=1920)
    result = page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm } = await import(new URL("swarm.js", main));
          const agents = document.getElementById('swarm-agents').firstChild;
          const quota = document.getElementById('swarm-quota').firstChild;
          const overlays = document.getElementById('swarm-overlays').firstChild;
          const changed = structuredClone(payload);
          changed.quota.rows[0].five_hour_left = 17;
          receiveSwarm(changed);
          const independent = agents.isConnected && overlays.isConnected && !quota.isConnected;
          const quotaText = document.getElementById('swarm-quota').textContent;
          const laterQuota = document.getElementById('swarm-quota').firstChild;
          const now = Date.now(); Date.now = () => now + 60000;
          receiveSwarm(structuredClone(changed));
          return { independent, quotaText, agesChanged: !agents.isConnected,
            resetsChanged: !laterQuota.isConnected, overlayKept: overlays.isConnected };
        }""",
        page.payload,
    )
    assert result["independent"] and "17%" in result["quotaText"]
    assert result["agesChanged"] and result["resetsChanged"] and result["overlayKept"]


@pytest.mark.feature("ledger-swarm-render-cost")
def test_identical_periodic_hive_reads_preserve_existing_rows(browser: Browser) -> None:
    page = HivesPage(browser, status(), 1920)
    try:
        page.tab.locator("#hive-desk").wait_for()
        result = page.tab.evaluate(
            """async () => {
              const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
              const { renderHives } = await import(new URL("hives.js", main));
              const first = document.getElementById('hive-desk');
              const original = window.fetch;
              let finish;
              const completed = new Promise((resolve) => { finish = resolve; });
              window.fetch = async (...args) => {
                const reply = await original(...args);
                if (String(args[0]).includes('/api/v1/hives')) {
                  const read = reply.json.bind(reply);
                  reply.json = async () => { const data = await read(); setTimeout(finish, 0); return data; };
                }
                return reply;
              };
              const now = Date.now(); Date.now = () => now + 16000;
              renderHives();
              await completed;
              window.fetch = original;
              return first === document.getElementById('hive-desk');
            }"""
        )
        assert result
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.feature("ledger-swarm-render-cost")
def test_demo_tables_fit_and_follow_desktop_column_rules(hives_page: Callable[..., Any], remote: bool) -> None:
    payload = status()
    payload["quota"]["rows"][0]["account"] = "nestorcolt_gmail_personal"
    payload["agents"][1].update(name="engineer-323133-20812", profile="frontend", overlays=["brain", "swarm-brain"])
    if remote:
        payload["executions"] = {
            "engineer-323133-20812": {
                "backend": "hive",
                "generation": 3,
                "pool": "development",
                "observed": "working",
                "seen_at": NOW_MS,
                "terminal_behind": False,
            }
        }
    payload["handoffs"] = [
        {
            "seat": "eng-3@rig",
            "at": NOW_MS,
            "reason": "recycle",
            "continuity": "confirmed",
            "binding": "live",
            "successor": "eng-7",
            "awaiting": "",
        }
    ]
    payload["context"] = {
        "cards": [
            {
                "task": "pb10",
                "brain": "swarm",
                "purpose": "implement",
                "receipt": "receipt",
                "receipt_state": "fresh",
                "delivery": ["delivered"],
                "items": [
                    {
                        "kind": "lesson",
                        "ref": "lesson:render",
                        "labels": ["trusted"],
                        "summary": "Preserve unchanged panel nodes.",
                    }
                ],
                "omitted": 0,
            }
        ]
    }
    page = hives_page()
    page.payload = payload
    page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm } = await import(new URL('swarm.js', main));
          receiveSwarm(payload);
        }""",
        payload,
    )
    page.tab.set_viewport_size({"width": 1920, "height": 1080})
    output = Path("test-results")
    output.mkdir(exist_ok=True)
    assert page.tab.eval_on_selector_all(
        "#hives-table th, #hives-table td",
        "cells => cells.every(cell => ['left', 'start'].includes(getComputedStyle(cell).textAlign))",
    )
    page.tab.screenshot(path=str(output / f"swarm-tab-{'remote' if remote else 'local'}-1920.png"))
    for table_id in ["quota-table", "agents-table"]:
        page.tab.locator(f"#{table_id}").scroll_into_view_if_needed()
        page.tab.screenshot(path=str(output / f"swarm-{table_id}-{'remote' if remote else 'local'}-1920.png"))
        geometry = page.tab.eval_on_selector(
            f"#{table_id}",
            """(table) => ({
              overflow: table.parentElement.scrollWidth > table.parentElement.clientWidth,
              layout: getComputedStyle(table).tableLayout,
              alignment: [...table.querySelectorAll('th, td')].map((cell) => getComputedStyle(cell).textAlign),
              grips: table.querySelectorAll('thead th [role="separator"]').length,
              columns: table.querySelectorAll('thead th').length,
              missingTips: [...table.querySelectorAll('td')].filter((cell) =>
                !cell.querySelector('.sw-acts') && cell.scrollWidth > cell.clientWidth + 1 &&
                !cell.dataset.tip).map((cell) => cell.textContent),

            })""",
        )
        assert not geometry["overflow"], (table_id, geometry)
        assert geometry["missingTips"] == [], (table_id, geometry)
        assert geometry["layout"] == "fixed", (table_id, geometry)
        assert all(value in {"left", "start"} for value in geometry["alignment"]), (table_id, geometry)
        assert geometry["grips"] == geometry["columns"] - 1, (table_id, geometry)
    page.tab.locator("#context-box").scroll_into_view_if_needed()
    page.tab.screenshot(path=str(output / f"swarm-context-{'remote' if remote else 'local'}-1920.png"))


@pytest.mark.parametrize("kind", ["agents", "seats"])
@pytest.mark.feature("ledger-swarm-render-cost")
def test_deep_link_page_expansion_settles_before_the_next_render(open_page: Callable[..., Any], kind: str) -> None:
    payload = status()
    if kind == "agents":
        payload["agents"] = [
            {**payload["agents"][1], "name": f"finished-{i}", "status": "finished", "state_since": NOW_MS + i}
            for i in range(55)
        ]
        target, table = "agent-finished-0", "swarm-agents"
    else:
        payload["handoffs"] = [
            {
                "seat": f"eng-{i}@rig",
                "at": NOW_MS,
                "reason": "recycle",
                "continuity": "confirmed",
                "binding": "live",
                "successor": "eng-new",
                "awaiting": "",
            }
            for i in range(55)
        ]
        target, table = "seat-eng-54@rig", "swarm-handoffs"
    page = open_page(payload)
    result = page.tab.evaluate(
        """async ({payload, target, table}) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { wanted } = await import(new URL('pages.js', main));
          const { receiveSwarm } = await import(new URL('swarm.js', main));
          wanted.id = target;
          receiveSwarm(structuredClone(payload));
          const shown = !!document.getElementById(target);
          const parent = document.getElementById(table), first = parent.firstChild;
          const observer = new MutationObserver(() => {});
          observer.observe(parent, { childList: true, subtree: true });
          receiveSwarm(structuredClone(payload));
          const changes = observer.takeRecords().length;
          observer.disconnect();
          return { shown, changes, retained: first === parent.firstChild };
        }""",
        {"payload": payload, "target": target, "table": table},
    )
    assert result == {"shown": True, "changes": 0, "retained": True}


@pytest.mark.feature("ledger-swarm-render-cost")
def test_context_revocation_settles_without_a_second_replacement(open_page: Callable[..., Any]) -> None:
    page = open_page(context_payload())
    answer(page, {"session:s-41": (200, {"data": {**FIXTURE["evidence"]["session:s-41"], "ref": "session:s-41"}})})
    item(page, 3).locator("button").click()
    item(page, 3).locator(".ctx-evidence").wait_for()
    result = page.tab.evaluate(
        """async (payload) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { renderContext } = await import(new URL('context.js', main));
          renderContext(payload);
          const parent = document.getElementById('swarm-context'), first = parent.firstChild;
          const observer = new MutationObserver(() => {});
          observer.observe(parent, { childList: true, subtree: true });
          renderContext(structuredClone(payload));
          const changes = observer.takeRecords().length;
          observer.disconnect();
          return { changes, retained: first === parent.firstChild, text: parent.textContent };
        }""",
        context_payload(revoked=True),
    )
    assert result["changes"] == 0 and result["retained"]
    assert "unavailable: the session was deleted by its owner" in result["text"]
    assert "queue refused" not in result["text"]


@pytest.mark.parametrize(
    "part, target",
    [
        ("agents", "swarm-agents"),
        ("quota", "swarm-quota"),
        ("recovery", "swarm-handoffs"),
        ("context", "context-box"),
        ("findings", "swarm-alert"),
    ],
)
@pytest.mark.feature("ledger-swarm-render-cost")
def test_unchanged_failed_reads_and_empty_recovery_preserve_panel_state(
    open_page: Callable[..., Any], part: str, target: str
) -> None:
    payload = status(agents=[], quota={"rows": []}, handoffs=[], context=None)
    page = open_page(payload)
    result = page.tab.evaluate(
        """async ({payload, part, target}) => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          const { receiveSwarm } = await import(new URL('swarm.js', main));
          const { resourceRead } = await import(new URL('read_state.js', main));
          const name = `swarm/${part}`, parent = document.getElementById(target);
          const redraw = () => receiveSwarm(structuredClone(payload));
          await resourceRead(name, () => Promise.reject(new Error('unreadable')), () => {}, redraw);
          const notice = document.querySelector(`[data-read-error="${name}"]`);
          const observer = new MutationObserver(() => {});
          observer.observe(parent, { childList: true, subtree: true });
          redraw();
          const failureChanges = observer.takeRecords().length;
          const noticeKept = notice === document.querySelector(`[data-read-error="${name}"]`);
          await resourceRead(name, () => Promise.resolve(null), () => {}, redraw);
          const recovered = !document.querySelector(`[data-read-error="${name}"]`) &&
            (['context', 'findings'].includes(part) ? parent.hidden : !!parent.children.length);
          observer.takeRecords();
          redraw();
          const successChanges = observer.takeRecords().length;
          observer.disconnect();
          return { failureChanges, noticeKept, recovered, successChanges };
        }""",
        {"payload": payload, "part": part, "target": target},
    )
    assert result == {"failureChanges": 0, "noticeKept": True, "recovered": True, "successChanges": 0}
