# Todoist tasks widget for Tesserae

Open Todoist tasks on an e-ink panel, for any Todoist filter query. For [Tesserae](https://github.com/dmellok/tesserae), the e-ink dashboard companion.

## How it works

1. In Todoist: **Settings → Integrations → Developer** and copy your API token.
2. Paste it into the widget's settings in Tesserae (stored as a plugin secret).
3. Per cell, set a [Todoist filter query](https://todoist.com/help/articles/introduction-to-filters-V98wIH): `today | overdue` (default), `#Work`, `p1`, `7 days`, `@errand`, ….

Tasks render overdue-first with Todoist priority colours, due dates (overdue in red), recurring markers and project names, plus a compact `count` fragment for tiny cells. Read-only — the widget never completes, adds, or edits tasks.

Talks to the unified Todoist API v1 and falls back to REST v2 paths automatically if needed.

## Install

Settings → Widgets → Browse community widgets → Install.

## Folders shipped

- `todoist_tasks`

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
