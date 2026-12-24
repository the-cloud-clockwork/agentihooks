### Fixed

- A task marked as a fix whose landing is in a repository no session loads closes without a fresh session receipt, which no session could ever write. A fix in agentihooks or in a bundle a live hive reports still waits for its receipt, and so does any fix while a live hive has not reported its bundle.
