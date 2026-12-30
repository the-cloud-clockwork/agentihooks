"""OTEL integration for agentihooks — lightweight, short-lived process safe.

Layer 2 telemetry: custom events and metrics from hook handlers.
Layer 1 (Claude Code native OTEL) uses the same endpoint via env vars.

Design constraints:
  - Hook processes are short-lived (one Python process per event)
  - BatchSpanProcessor / BatchLogRecordProcessor — non-blocking export;
    emit returns immediately, a background thread batches + ships. Short
    hook processes may lose the tail on exit, but hooks MUST NOT block
    on OTel I/O.
  - No-op when OTEL SDK not installed or endpoint not configured
  - A normal exit flushes once, for FLUSH_TIMEOUT_SEC at most; the SDK's own
    exit handlers would join their export threads for up to 30s each
"""

from __future__ import annotations

import atexit
import hashlib
import os
import time
from functools import partial
from pathlib import Path
from typing import Any, cast

from hooks.compat import fcntl

_tracer = None
_meter = None
_log_emitter = None
_initialized = False
_gauges: dict[str, Any] = {}
_counters: dict[str, Any] = {}
_histograms: dict[str, Any] = {}
GAUGE = "gauge"
BARE_GAUGE = "bare gauge"
SECONDS_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 45, 60, 90, 120, 180, 240, 300, 384, 600, 900)
_providers: list = []
FLUSH_TIMEOUT_SEC = 1.0
FLUSH_COOLDOWN_SEC = 60


def _can_init() -> bool:
    """Check if a collector is configured and hooks telemetry is enabled."""
    from hooks.config import OTEL_HOOKS_ENABLED, hook_collector

    return OTEL_HOOKS_ENABLED and bool(hook_collector(os.environ)[0])


def _collector_endpoints() -> tuple[str, dict[str, str]]:
    """Protocol and per-signal exporter endpoint; an HTTP exporter given an endpoint posts to it verbatim."""
    from hooks.config import hook_collector

    endpoint, protocol = hook_collector(os.environ)
    protocol = protocol or "grpc"
    signals = ("traces", "metrics", "logs")
    if protocol == "grpc":
        return protocol, dict.fromkeys(signals, endpoint)
    return protocol, {signal: f"{endpoint.rstrip('/')}/v1/{signal}" for signal in signals}


# ---------------------------------------------------------------------------
# Defensive worker — all OTEL SDK work happens in a daemon thread so gRPC /
# exporter hangs (C-extension socket blocking) never stall the hook.
# SIGALRM-based timeouts do NOT work here because C code doesn't yield to the
# Python signal handler. Threading is the only reliable isolation.
# ---------------------------------------------------------------------------

import queue as _queue
import threading as _threading

_worker: _threading.Thread | None = None
_q: _queue.Queue | None = None
_init_done = _threading.Event()  # set once _init_sdk finishes (success OR fail)
_flush_waits = _threading.Event()
_worker_lock = _threading.Lock()
_counts: dict[tuple[str, str, str], int] = {}
_counts_lock = _threading.Lock()


def _ensure_worker() -> None:
    """Start the daemon worker thread if not already running."""
    global _worker, _q
    if _worker is not None:
        return
    with _worker_lock:
        if _worker is not None:
            return
        _q = _queue.Queue(maxsize=1000)
        _worker = _threading.Thread(target=_worker_loop, name="otel-worker", daemon=True)
        _worker.start()


def _worker_loop() -> None:
    """Init OTEL SDK, then drain queue forever. All SDK calls happen here."""
    try:
        if _can_init():
            try:
                _init_sdk()
            except Exception:
                pass
    finally:
        _init_done.set()

    while True:
        try:
            op = _q.get()  # blocks forever waiting for work
        except Exception:
            continue
        try:
            _dispatch_op(op)
        except Exception:
            pass


def _dispatch_op(op: tuple) -> None:
    """Execute a queued OTEL op in the worker thread."""
    kind = op[0]
    if kind == "event":
        _, name, attrs = op
        if _log_emitter is None:
            _count(attrs, "events", "unsupported")
            return
        from opentelemetry._logs import LogRecord, SeverityNumber

        attrs = {**_correlation(attrs), **attrs}
        attrs["event.name"] = name
        attrs["event.timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        _log_emitter.emit(
            LogRecord(timestamp=time.time_ns(), body=name, severity_number=SeverityNumber.INFO, attributes=attrs)
        )
    elif kind in (GAUGE, BARE_GAUGE):
        _set_gauge(op)
    elif kind == "counter":
        _add_counter(cast(tuple[str, str, float, dict[str, str]], op))
    elif kind == "histogram":
        _record_histogram(op)
    elif kind == "flush":
        _flush_waits.clear()
        try:
            succeeded = True
            for provider in _providers:
                if provider.force_flush(int(FLUSH_TIMEOUT_SEC * 1000)) is False:
                    succeeded = False
            op[2][0] = succeeded
        finally:
            op[1].set()


def _set_gauge(op: Any) -> None:
    """Sets a queued gauge value, creating the gauge on first use; a bare one goes without the correlation envelope."""
    kind, name, value, attrs = op
    meter: Any = _meter
    if meter is None:
        _count(attrs, "gauges", "unsupported")
        return
    if name not in _gauges:
        _gauges[name] = meter.create_gauge(name)
    _gauges[name].set(value, {**_correlation(attrs), **attrs} if kind == GAUGE else attrs)


def _add_counter(op: tuple[str, str, float, dict[str, str]]) -> None:
    """Adds a queued counter increment, creating the counter on first use."""
    _, name, value, attrs = op
    meter: Any = _meter
    if meter is None:
        _count(attrs, "counters", "unsupported")
        return
    if name not in _counters:
        _counters[name] = meter.create_counter(name)
    _counters[name].add(value, attrs)


def _record_histogram(op: Any) -> None:
    """Records a queued histogram value in seconds, creating the histogram on first use."""
    _, name, value, attrs = op
    meter: Any = _meter
    if meter is None:
        _count(attrs, "histograms", "unsupported")
        return
    if name not in _histograms:
        _histograms[name] = meter.create_histogram(name, unit="s", explicit_bucket_boundaries_advisory=SECONDS_BUCKETS)
    _histograms[name].record(value, attrs)


def _correlation(attrs: dict) -> dict:
    from hooks.observability.correlation import resolve

    return resolve(str(attrs.get("session.id") or ""))


def init() -> None:
    """Initialize OTEL providers. Call once per hook process.

    No-op if:
      - OTEL SDK is not installed (ImportError)
      - OTEL_HOOKS_ENABLED is false
      - no collector is set (AGENTIHOOKS_OTLP_ENDPOINT or OTEL_EXPORTER_OTLP_ENDPOINT)
    """
    # init() is now just "ensure worker thread is running". The worker
    # does the actual SDK bootstrap off the main thread so exporter hangs
    # never block the hook.
    global _initialized
    if _initialized:
        return
    _initialized = True
    _ensure_worker()


def _init_sdk() -> None:
    """Actual SDK bootstrap — runs INSIDE the worker thread. Never called directly.

    May block indefinitely on gRPC channel creation if the collector is
    unreachable; that's fine because this is a daemon thread and the main
    hook thread never waits on it.
    """
    global _tracer, _meter, _log_emitter
    try:
        from opentelemetry import metrics, trace
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        from hooks.config import OTEL_HOOKS_SERVICE_NAME

        protocol, endpoints = _collector_endpoints()
        if protocol == "grpc":
            from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter as GrpcMetricExporter
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            from hooks.observability.otel_gauge import ONCE

            OTLPMetricExporter = partial(GrpcMetricExporter, preferred_temporality=ONCE)
        else:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            from hooks.observability.otel_delta import HttpMetricExporter as OTLPMetricExporter

        resource = Resource.create({"service.name": OTEL_HOOKS_SERVICE_NAME})

        # Traces — immediate export (safe for short-lived processes)
        tp = TracerProvider(resource=resource, shutdown_on_exit=False)
        tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoints["traces"])))
        trace.set_tracer_provider(tp)
        _tracer = trace.get_tracer("agentihooks")

        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=endpoints["metrics"]), export_interval_millis=60_000
        )
        mp = MeterProvider(resource=resource, metric_readers=[reader], shutdown_on_exit=False)
        metrics.set_meter_provider(mp)
        _meter = metrics.get_meter("agentihooks")

        # Logs/Events — immediate export (matches Claude Code's event pattern)
        lp = LoggerProvider(resource=resource, shutdown_on_exit=False)
        lp.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoints["logs"])))
        _log_emitter = lp.get_logger("agentihooks")
        _providers.extend((tp, mp, lp))
        atexit.register(_flush_at_exit)

    except Exception:
        pass  # OTEL SDK not installed or init failed — all functions remain no-ops


LANGFUSE_EXPORT_TIMEOUT_SEC = 10


def langfuse_exporter_config() -> dict | None:
    """Endpoint and headers of the Langfuse trace exporter; None when disabled or a key is missing."""
    import base64

    from hooks import config

    public_key, secret_key = config.OTEL_LANGFUSE_PUBLIC_KEY, config.OTEL_LANGFUSE_SECRET_KEY
    if not (config.OTEL_LANGFUSE_ENABLED and config.OTEL_LANGFUSE_ENDPOINT and public_key and secret_key):
        return None
    auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    headers = {"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"}
    if config.OTEL_LANGFUSE_HOST_HEADER:
        headers["Host"] = config.OTEL_LANGFUSE_HOST_HEADER
    return {"endpoint": f"{config.OTEL_LANGFUSE_ENDPOINT.rstrip('/')}/v1/traces", "headers": headers}


def langfuse_exporter():
    """OTLP HTTP span exporter for Langfuse, or None when it is not configured."""
    settings = langfuse_exporter_config()
    if settings is None:
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter(
        endpoint=settings["endpoint"], headers=settings["headers"], timeout=LANGFUSE_EXPORT_TIMEOUT_SEC
    )


def get_tracer(name: str | None = None) -> Any:
    """Return OTEL tracer, or None if not yet initialized.

    Blocks up to 50ms waiting for the worker's first init pass. If the
    collector is unreachable and init is still stuck, returns None and
    the caller's `if tracer:` guard keeps us non-blocking.
    """
    init()
    _init_done.wait(timeout=0.05)
    if name is not None and _tracer is not None:
        from opentelemetry import trace

        return trace.get_tracer(name)
    return _tracer


def get_meter():
    """Return OTEL meter, or None if not yet initialized. See get_tracer."""
    init()
    _init_done.wait(timeout=0.05)
    return _meter


def emit_event(name: str, attributes: dict[str, str] | None = None) -> None:
    """Enqueue an OTEL log event for the worker thread. Always non-blocking.

    A full queue drops the event and counts it; hook latency outranks telemetry.
    """
    _enqueue("events", ("event", name, dict(attributes or {})))


def record_gauge(name: str, value: float, attributes: dict[str, str] | None = None, *, correlated: bool = True) -> None:
    """Enqueue a gauge metric for the worker thread. Always non-blocking. Uncorrelated, it carries only its attributes."""
    _enqueue("gauges", (GAUGE if correlated else BARE_GAUGE, name, float(value), dict(attributes or {})))


def add_counter(name: str, value: float, attributes: dict[str, str] | None = None) -> None:
    """Enqueue a counter increment for the worker thread. Always non-blocking."""
    _enqueue("counters", ("counter", name, float(value), dict(attributes or {})))


def record_histogram(name: str, value: float, attributes: dict[str, str] | None = None) -> None:
    """Enqueue a histogram value in seconds for the worker thread. Always non-blocking."""
    _enqueue("histograms", ("histogram", name, float(value), dict(attributes or {})))


def _count(attrs: dict, signal: str, outcome: str) -> None:
    key = (str(attrs.get("session.id") or ""), signal, outcome)
    with _counts_lock:
        _counts[key] = _counts.get(key, 0) + 1


def _enqueue(signal: str, op: tuple) -> None:
    init()
    attrs = op[-1]
    if _q is None:
        _count(attrs, signal, "unsupported")
        return
    try:
        _q.put_nowait(op)
    except _queue.Full:
        _count(attrs, signal, "dropped")
        return
    _count(attrs, signal, "queued")


def _ask_flush(done: _threading.Event, result: list[bool]) -> bool:
    try:
        _q.put_nowait(("flush", done, result))
    except _queue.Full:
        return False
    return True


def _flush_pending() -> bool:
    done = _threading.Event()
    result = [False]
    return _ask_flush(done, result) and done.wait(FLUSH_TIMEOUT_SEC) and result[0]


def _flush_at_exit() -> None:
    """Give the collector one bounded flush; a forked child has no worker and exits at once."""
    if _worker is not None and _worker.is_alive():
        _flush_pending()


def flush_soon() -> None:
    """Queue a flush and return at once; while one waits, later signals go with the next export."""
    if _q is None or _flush_waits.is_set():
        return
    _flush_waits.set()
    if not _ask_flush(_threading.Event(), [False]):
        _flush_waits.clear()


def flush() -> None:
    if _q is None:
        return
    _persist_counts(_drain())


def _persist_counts(confirmed: bool) -> None:
    """Writes this process's signal counts; queued signals a failed or skipped flush leaves are unconfirmed."""
    from hooks.observability import signals

    with _counts_lock:
        counts = dict(_counts)
        _counts.clear()
    if not confirmed:
        for (session, signal, outcome), count in list(counts.items()):
            if outcome == "queued":
                counts[(session, signal, "unconfirmed")] = count
    signals.record(counts)


def _drain() -> bool:
    from hooks.config import AGENTIHOOKS_HOME, hook_collector

    endpoint, protocol = hook_collector(os.environ)
    if not endpoint:
        return _flush_pending()
    key = hashlib.sha256(f"{endpoint}|{protocol}".encode()).hexdigest()
    state = Path(AGENTIHOOKS_HOME) / "telemetry" / f"flush-{key}"
    try:
        if state.exists() and time.time() < state.stat().st_mtime + FLUSH_COOLDOWN_SEC:
            return False
        if _flush_pending():
            state.unlink(missing_ok=True)
            return True
        state.parent.mkdir(parents=True, exist_ok=True)
        with state.with_suffix(".lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            if state.exists() and time.time() < state.stat().st_mtime + FLUSH_COOLDOWN_SEC:
                return False
            state.touch()
            from hooks.common import log

            log(f"Telemetry flush failed; skipping flush waits for {FLUSH_COOLDOWN_SEC}s")
    except OSError:
        return False
    return False
