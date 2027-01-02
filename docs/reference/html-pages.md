---
title: Saved HTML pages
parent: Reference
nav_order: 92
---

# Saved HTML pages

The packaged create-html-artifact skill retains HTML reports and other agent-created pages in `~/.agentihooks/html-pages`. Its start page at http://127.0.0.1:8767 lists each title, creation date, repository and seat. Each saved version has an immutable address and its own copy of relative assets. Deleting the source scratch folder or worktree leaves the page available. Pages never expire automatically.

`agentihooks init` installs and enables the Linux user service `agentihooks-html-pages.service`. It starts with the user's default target after a reboot and restarts after failure. The unit runs installed code rather than an agent worktree. A port conflict is an error; the server always keeps port 8767. On platforms without a user systemd service, installation reports the missing startup support while retaining the files. A real reboot remains a separate live proof from a service restart.

Create a report through the installed skill's `scripts/render.py --spec FILE --repository PATH`. An optional `--output FILE` also leaves a local copy. Keep arbitrary page assets in a dedicated directory and import them with its `scripts/serve.py --directory FOLDER --repository PATH`; this works for earlier pages without a server marker. Repeating an unchanged import returns the same saved address. `--save-only` retains the pages without starting a service.

Find pages from a new agent session:

```bash
python3 -m scripts.lifecycle.html_pages list --repository "$REPOSITORY"
python3 -m scripts.lifecycle.html_pages list --seat "$SEAT"
```

Every page is recorded with its title, UTC date and address in the repository's monthly `learnings/YYYY/MM/learnings.md` and the permanent store's `seat-learnings/SEAT/learnings.md`. Swarm sessions also write a normal learned note. The permanent seat record and catalog stay when the count limit of a seat retires an ordinary seat note. The package global rule instructs later agents to search these records when asked for a previous page.

`AGENTIHOOKS_HTML_HOME` selects the permanent root before installation; its default is the `html-pages` folder under `AGENTIHOOKS_HOME` or `~/.agentihooks`. Keep it on persistent storage, back it up with the user's data and never put it under a scratch lifecycle root. Changing its location changes the store the service reads; move the whole folder and rerun `agentihooks init` to retain existing URLs.

A loopback address opens only on the machine holding the store. A headless hive retains pages on its persistent disk and must label their addresses as machine local. Shared hosting for operator-accessible hive bookmarks is a separate task. Saving locally does not publish an artifact to the ledger.
