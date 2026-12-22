---
priority: 2
description: Every generated HTML page is retained permanently, has a fixed machine local address and is recorded in repository and seat learnings
alwaysApply: true
---

# Permanent HTML pages

Every HTML page an agent creates is kept. Use the packaged create-html-artifact skill for rendered reports and its serve command to retain any other HTML page and its relative assets. Keep page assets in a dedicated folder. Scratch directories and worktrees are input locations; they never own the only retained copy. Save each changed page as a new version so an existing bookmark keeps its original content. Never delete retained pages unless the operator asks.

The authoritative catalog and files live in `~/.agentihooks/html-pages`, grouped by canonical repository identity. The start page is http://127.0.0.1:8767. Plain `agentihooks init` registers its boot service. Never choose a different free port for it. Pages and catalog records have no automatic expiry.

Record each page's title, UTC date and address in the repository monthly `learnings/YYYY/MM/learnings.md` and the seat page learnings. The skill does this. A swarm learned note also points to the page; the permanent catalog remains after ordinary seat notes expire.

Before answering a request for a previous page, search the catalog with `python3 -m scripts.lifecycle.html_pages list --repository "$REPOSITORY"`. Read the repository learning entries and, for seat history, use the installed skill's `serve.py --list --seat "$SEAT"`. Do not infer absence from the current conversation or the short seat brief.

Addresses open only on the machine that stores the page. A headless hive keeps pages on its persistent disk; explicitly state that limitation and never present its loopback URL as an operator bookmark. Retention does not publish a file to a ledger.
