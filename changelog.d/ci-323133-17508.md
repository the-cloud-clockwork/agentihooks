### Changed

- A step of the record store that writes several records waits once for the message servers, for the answer of its commit. It also waited for an answer to the first message of its batch, which took 0.465 s of the 1.12 s an average write held the lab queue's turn on 27 December. When the server answers that the batch is incomplete, nothing was stored and the batch is sent once more with that wait, so a refusal is still raised as the server names it.
