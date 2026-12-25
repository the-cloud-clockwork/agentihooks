### Fixed

- A hub claim on NATS records asks for the records of each step in one request and writes the claim, the execution and its launch check in one atomic batch, about 25 requests in a row in place of 150, so a slow store no longer makes a claim late by itself. A claim whose records moved reads once more and is refused with nothing stored when they moved again (#16068).
