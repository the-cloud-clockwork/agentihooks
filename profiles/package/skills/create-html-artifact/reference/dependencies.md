# Dependencies

Python 3.10+ runs rendering and the detached loopback server using the standard library. Shutdown requires the host's `ps` command to verify the process command before signaling it. A missing system dependency is installed in a pane you open; the operator only types the sudo password.

Chart.js 4.4.8 and chartjs-chart-financial 0.2.1 are browser libraries fetched from pinned jsDelivr URLs. A table/stat/heatmap-only page emits no external scripts; candlestick loads both libraries, other charts load only Chart.js. No npm installation or vendored library is required. Chart data tables remain available when a CDN is unreachable.

The color palette uses the validated first three categorical slots from the data-visualization reference in both modes. Light aqua requires the table view for contrast relief. The series cap enforces the all-pairs categorical distinction limit. The palette validator checked both modes with the page's actual chart surfaces; it is a static color calculation, not a behavioral test.
