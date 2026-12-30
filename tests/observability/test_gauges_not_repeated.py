import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

RECORDS = """
from hooks.observability import otel

otel.FLUSH_TIMEOUT_SEC = 30
for session in ("ended", "runs", "runs"):
    otel.record_gauge("probe", 1, {"session.id": session})
    otel._flush_pending()
"""
GRPC_EXPORTERS_THAT_SPEAK_HTTP = """
import importlib
import sys

for name in ("", "._log_exporter", ".metric_exporter", ".trace_exporter"):
    stand_in = importlib.import_module("opentelemetry.exporter.otlp.proto.http" + name)
    sys.modules["opentelemetry.exporter.otlp.proto.grpc" + name] = stand_in
"""


@pytest.fixture
def collector() -> Iterator[tuple[str, list[str]]]:
    heard: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            for resource in ExportMetricsServiceRequest.FromString(body).resource_metrics:
                for metric in (metric for scope in resource.scope_metrics for metric in scope.metrics):
                    for point in metric.gauge.data_points if metric.name == "probe" else ():
                        heard.extend(item.value.string_value for item in point.attributes if item.key == "session.id")
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", heard
    server.shutdown()
    server.server_close()


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize(
    ("protocol", "path", "exporters"),
    [("http/protobuf", "", ""), ("grpc", "/v1/metrics", GRPC_EXPORTERS_THAT_SPEAK_HTTP)],
)
def test_a_gauge_leaves_once_for_each_time_it_was_recorded_and_never_again(
    collector: tuple[str, list[str]], tmp_path: Path, protocol: str, path: str, exporters: str
) -> None:
    endpoint, heard = collector
    environ = {
        **os.environ,
        "AGENTIHOOKS_HOME": str(tmp_path / "home"),
        "AGENTIHOOKS_OTLP_ENDPOINT": f"{endpoint}{path}",
        "AGENTIHOOKS_OTLP_PROTOCOL": protocol,
        "OTEL_HOOKS_ENABLED": "true",
    }
    done = subprocess.run(
        [sys.executable, "-c", exporters + RECORDS],
        cwd=Path(__file__).resolve().parents[2],
        env=environ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert heard == ["ended", "runs", "runs"]
