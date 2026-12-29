"""The temporality that exports a gauge only when it was recorded since the last export. By default the SDK repeats the last
value of every gauge for as long as its process lives, so a session that ended stays in the metric, and after 2000 sessions
it reports no new one."""

from opentelemetry.sdk.metrics import _Gauge  # pyright: ignore[reportPrivateUsage]
from opentelemetry.sdk.metrics.export import AggregationTemporality

ONCE: dict[type, AggregationTemporality] = {_Gauge: AggregationTemporality.DELTA}
