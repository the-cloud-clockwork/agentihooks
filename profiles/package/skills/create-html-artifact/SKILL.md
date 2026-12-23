---
name: create-html-artifact
description: Create and recover permanent HTML pages with tables or charts, kept by repository and listed at one fixed local address. Use for create HTML artifact, visualize data, show it in the browser, or finding an earlier page.
argument-hint: "--spec FILE --repository PATH"
---

# Create HTML Artifact

Read [reference/specification.md](reference/specification.md) for the existing JSON contract. Choose supported panels, units, sources and a supported conclusion. Use the actual installed skill directory supplied by the harness.

Render the specification with `python3 "$SKILL_DIR/scripts/render.py" --spec "$SPEC" --repository "$REPOSITORY"`. The renderer keeps the page permanently and returns its file, title, UTC date and machine local address. An optional `--output FILE` also writes a requested local copy. Every page stays under `~/.agentihooks/html-pages`, grouped by repository, independently of scratch and worktree cleanup.

The chat answer comes first, with the verdict and the deciding rows in priority order; the page link follows as the full view.

Serve or recover pages with `python3 "$SKILL_DIR/scripts/serve.py"`. Plain `agentihooks init` registers the fixed-port user service; its start page is http://127.0.0.1:8767. Refuse a port conflict; never choose another port for an existing bookmark. `--directory FOLDER --repository PATH` imports existing HTML pages and their relative assets before returning their lasting addresses. `--list --repository PATH` finds prior pages. `--list --seat SEAT` finds the seat's pages after ordinary learned notes expire.

Each page is recorded with its title, date and address in repository monthly learnings and seat page learnings. Swarm sessions also receive an ordinary learned note. The catalog is authoritative and pages never expire automatically. Keep files unless the operator explicitly requests their removal. Retention is local and does not publish to the ledger.

Every HTML page an agent creates is kept. Keep arbitrary page assets in a dedicated folder and save changed pages as new versions so existing bookmarks keep their original content. Scratch directories and worktrees never own the only retained copy.

Before answering a request for a previous page, search the permanent repository catalog and read the repository and seat learning records. Do not infer absence from the current conversation or the short seat brief. Use `python3 -m scripts.lifecycle.html_pages list --repository "$REPOSITORY"` or the seat lookup above.

On a hive without a screen, keep the page on persistent local disk and say that its address opens only on that machine. Never present that hive loopback address as an operator bookmark. Shared hosting is a separate capability.

Preserve the shared template and palette. Tables never scroll vertically; wide tables and heatmaps use the full row. Tables work offline; chart dependencies and recovery are documented in [reference/dependencies.md](reference/dependencies.md). Never put credentials in a page. Never use this skill for credentials, payment collection or impersonation.
