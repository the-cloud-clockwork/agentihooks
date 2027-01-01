## 1. Deliveries above the cap

- In a repository with a merge queue, refresh the observed head before queue mutation, including retries and direct squash.
- Keep related work above the `AGENTIHOOKS_CODEREVIEW_FILELIMIT` cap whole: record its measured changed file count and send it to the master, whose checked decision for the observed head admits it. Work in another repository ships as that repository's own delivery.
