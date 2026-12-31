import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
    from scripts.events import state
    from scripts.swarm import fresh_proof, metrics, metrics_outbox, naming
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.tick import engine, pool, registry, sites
    from scripts.tick.deadline import Deadline
    from scripts.tick.step import Context, Domain
    from scripts.tick.steps import CallStep, PassBox, pass_domains
    from scripts.tick.steps.host import held

    for outcome in ("failed", "dropped"):
        owner = naming.build("engineer", "123456", 1)
        slug: str = cast(Any, naming).proof_slug(
            {"AGENTIHOOKS_AGENT_NAME": owner, "AGENTIHOOKS_SWARM_TASK": f"metrics-after-health-{outcome}"}
        )
        store: Any = RedisStore(fresh_proof.memory_client())
        store.create(SwarmConfig(slug, "/repo", 1, 0))
        now = 1_800_000_000_000
        state.for_store(store, metrics.BUCKET, {}).create(slug, str(now).encode())
        box = PassBox()
        values: dict[str, Any] = {
            "slug": slug,
            "store": store,
            "doc": {"tasks": []},
            "view": None,
            "ledger": None,
            "count": 1,
        }

        class View:
            def __init__(self) -> None:
                self.values, self.box = values, box

            def read(self, domain: Domain, key: str) -> object | None:
                return self.box if key == "box" else self.values.get(key)

        def health(_cli: Any, _get: Any) -> None:
            raise RuntimeError("planted unavailable health result")

        records: list[Any] = []
        finished = Event()

        def complete(rows: tuple[Any, ...]) -> None:
            records.extend(rows)
            finished.set()

        step = next(step for step in registry.steps() if step.name == "metrics record")
        health_step = CallStep(
            "health findings", "wrapper events", held(health), writes=pass_domains("found"), lane=step.lane
        )
        groups = (health_step.group, step.group)
        graph = registry.site_edges((health_step, step), groups)
        tick_sites = sites.TickSites(values, box, {}, lambda: 1)
        gate = engine.SiteGate({}, tick_sites.shut, sites=groups)
        with TemporaryDirectory() as folder:
            spool = Path(folder) / "metrics.sqlite"
            environ = {metrics_outbox.URL_ENV: "http://127.0.0.1:1", metrics_outbox.USER_ENV: "planted"}
            with (
                patch.dict(os.environ, environ, clear=True),
                patch.object(metrics_outbox, "spool_path", return_value=spool),
                patch.object(metrics_outbox, "post", return_value=False),
                pool.running(critical_s=1.0, slow_s=0.0 if outcome == "dropped" else 1.0, reserves={}),
            ):
                with patch("scripts.swarm.cli.now_ms", return_value=now):
                    engine.run_graph(graph, Context(View(), Deadline.after(3.0)), finished=complete, gate=gate)
                    if not finished.wait(5.0):
                        return False
            outbox = metrics_outbox.Outbox(spool, None)
            try:
                collected = cast(Any, outbox).recent(metrics.TICKS.name, now)
            finally:
                outbox.close()
            result = next((row for row in records if row.name == step.name), None)
            if result is None or result.skipped or result.abandoned or len(collected) != 1:
                return False
    return True
