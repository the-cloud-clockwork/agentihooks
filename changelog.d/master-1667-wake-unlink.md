### Fixed

- The unlink of an orphan scheduler wake key sits with the record steps, under a Semgrep rule of its own that accepts it only as one step that checks the list type and the missing end and deletes. The rule on the scheduler files is unchanged and finds nothing there.
