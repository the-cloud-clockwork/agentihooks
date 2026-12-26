### Fixed

- The memory the CI lab reports for a unit counts the pages its processes share
  once: a Semgrep unit read three times what it held, so nothing could set its
  charge from the figure.
