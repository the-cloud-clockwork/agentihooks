# HTML specification

`render.py` consumes JSON. Required top-level fields: `title`, `conclusion`, and a nonempty `panels` array. Optional fields: `subtitle`, `sources` (HTTPS label/url pairs), and `notes` (text strings).

All output uses the shared palette, two columns above 900 CSS pixels, one column below, and a conclusion after the panels. Tables never scroll vertically: they have no height cap, text cells wrap, numbers stay on one line, and a table with more than four columns or a heatmap with more than three `x` labels spans both columns. A table scrolls sideways only when it is wider than the screen. Never narrow columns or split a table by hand to fit it. Parameters control content, units, precision and chart labels; arbitrary HTML and script are not accepted.

## Tables and statistics

```json
{
  "title": "Model comparison",
  "subtitle": "USD per million tokens",
  "conclusion": "The cheapest model differs from the highest-scoring model.",
  "panels": [
    {
      "type": "table",
      "title": "Cheaper models",
      "description": "Sorted by equal-token input plus output price.",
      "columns": [
        {"key": "name", "label": "Model"},
        {"key": "input", "label": "Input", "format": "money", "decimals": 3},
        {"key": "score", "label": "Score", "format": "number"}
      ],
      "rows": [{"name": "Example model", "input": 0.1, "score": null}]
    },
    {"type": "stat", "title": "Catalog size", "value": 12, "unit": "models"}
  ],
  "sources": [{"label": "AWS pricing", "url": "https://aws.amazon.com/bedrock/pricing/"}],
  "notes": ["Example data only."]
}
```

Column formats: `text` (default), `number`, `money` (USD), `percent` (fraction). Missing values display a dash. `decimals` defaults to two and supports zero through six. Numeric formats require finite JSON numbers, not numeric strings. Rows are objects keyed by column key.

## Charts

Each chart has `title`, `type`, optional `description`, `xLabel`, `yLabel`, and `series`. A series has `name` and `values`. One through three series are supported; facet additional series into another panel. Values are finite numbers. Every chart includes a data table. Chart.js 4.4.8 and chartjs-chart-financial 0.2.1 are loaded from pinned jsDelivr URLs; without network access the data table remains usable.

`bar`, `line`, `area`: add `labels`, with exactly one value per label per series.

```json
{"type":"line","title":"Monthly spend","labels":["Jan","Feb","Mar"],"xLabel":"Month","yLabel":"USD","series":[{"name":"Spend","values":[20,25,22]}]}
```

`pie`, `doughnut`: one series, one through three labels, nonnegative values with a positive sum. Aggregate additional categories into Other before rendering.

```json
{"type":"pie","title":"Traffic share","labels":["Input","Output"],"series":[{"name":"Tokens","values":[70,30]}]}
```

`scatter`: values are numeric `x`/`y` objects, no labels required.

```json
{"type":"scatter","title":"Latency versus cost","xLabel":"Seconds","yLabel":"USD","series":[{"name":"Requests","values":[{"x":1.2,"y":0.02},{"x":2.1,"y":0.03}]}]}
```

`candlestick`: values have numeric `x`, `o`, `h`, `l`, `c`; low must be at or below open and close, and high at or above them. `x` uses a linear axis; supply epoch milliseconds if a timestamp axis is required and label the axis accordingly.

```json
{"type":"candlestick","title":"Daily price","xLabel":"Day","yLabel":"USD","series":[{"name":"Price","values":[{"x":1,"o":10,"h":14,"l":9,"c":12},{"x":2,"o":12,"h":13,"l":8,"c":9}]}]}
```

`heatmap`: `x` and `y` label arrays, with `values` as a nonnegative matrix whose rows match `y` and columns match `x`. Sequential shading represents magnitude; labels and the data table preserve exact values.

```json
{"type":"heatmap","title":"Requests","x":["Mon","Tue"],"y":["Morning","Evening"],"values":[[10,20],[5,15]]}
```

## Output lifecycle

`render.py --spec SPEC --repository REPOSITORY` saves an immutable page in the permanent repository catalog. An optional `--output FILE` also leaves a local copy. `serve.py --directory OUTPUT --repository REPOSITORY` imports existing HTML files and their relative assets. An unchanged complete asset set reuses its saved address; changed HTML or assets get a new version while earlier addresses keep their original content.

The start page is http://127.0.0.1:8767. The server uses fixed port 8767 and verifies its health identity before reporting a working address. It serves the catalog, health endpoint and retained page assets. `agentihooks init` enables the Linux user service `agentihooks-html-pages.service`, which starts after login following a reboot and restarts after failure.

`serve.py --stop` stops that named service and keeps every page and catalog record. Deletion is a separate explicit operator action. Source scratch and worktree cleanup leaves the permanent copy available. Every page's title, UTC date and address are recorded in repository and seat learnings; `serve.py --list --repository REPOSITORY` finds it from a later session. A hive address opens only on that machine and must be labeled accordingly.
