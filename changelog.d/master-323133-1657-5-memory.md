### Changed

- The NATS servers that tests start keep their stores in memory, so a slow runner disk no longer makes those tests run into their time limit.
- When a NATS server that a test starts exits at once, the test shows the last lines of its log, and a server whose port was taken is started once more on another port.
