# Dependencies

Python 3.12+ runs rendering, permanent storage and the loopback server using the standard library. Linux systemd user services provide startup after login following a reboot and restart after failure; plain `agentihooks init` enables the service on fixed port 8767. Shutdown stops the named service and keeps every file. A missing system dependency is installed in a pane you open; the operator only types the sudo password.

Chart.js 4.4.8 and chartjs-chart-financial 0.2.1 are browser libraries fetched from pinned jsDelivr URLs. A table/stat/heatmap-only page emits no external scripts; candlestick loads both libraries, other charts load only Chart.js. No npm installation or vendored library is required. Chart data tables remain available when a CDN is unreachable.

The color palette uses the validated first three categorical slots from the data-visualization reference in both modes. Light aqua requires the table view for contrast relief. The series cap enforces the all-pairs categorical distinction limit. The palette validator checked both modes with the page's actual chart surfaces; it is a static color calculation, not a behavioral test.
