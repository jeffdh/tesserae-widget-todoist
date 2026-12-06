# Todoist tasks widget for Tesserae

Open Todoist tasks on an e-ink panel, for any Todoist filter query. For [Tesserae](https://github.com/dmellok/tesserae), the e-ink dashboard companion.

## How it works

1. In Todoist: **Settings → Integrations → Developer** and copy your API token.
2. Paste it into the widget's settings in Tesserae (stored as a plugin secret).
3. Per cell, set a [Todoist filter query](https://todoist.com/help/articles/introduction-to-filters-V98wIH): `today | overdue` (default), `#Work`, `p1`, `7 days`, `@errand`, ….

Tasks render overdue-first with Todoist priority colours, due dates (overdue in red), recurring markers and project names, plus a compact `count` fragment for tiny cells. Existing placements use the read-only Open tasks mode.

Open tasks uses the unified Todoist API v1 with a REST v2 fallback.

### Daily checklist

Choose **Daily checklist** in each grid cell. Set a project ID or leave it blank to use the cell’s filter query. The checklist includes eligible open tasks and completions for the current day in Tesserae’s household timezone. The title, visible row limit and progress bar are configurable per cell.

**Allow checklist completion** enables whole-row taps on a host with widget action support. Todoist schedules the next occurrence. The widget rechecks each occurrence before closing it and reuses its Sync command UUID across retries in the same server session. After a restart, refresh the display before tapping. A simultaneous edit in another Todoist client can occur between the final read and the close command.

## Test the checklist on a Mac

Use sibling checkouts of `tesserae` and `tesserae-widget-todoist` with the interactive widget changes in both. Run these commands from the widget checkout. They use the host's development virtual environment. On a fresh checkout, create it with `(cd ../tesserae && uv sync --extra dev)`.

For the edit-and-test loop, run:

```sh
./dev/test-local
```

This runs the widget's Python and JavaScript tests and the host's fixture-based manifest tests. It exercises device pairing, stale frames, duplicate taps, retries after a lost response and recurring-task completion. The JavaScript tests use the Node executable bundled with Playwright.

For a clickable E1003, run:

```sh
../tesserae/.venv/bin/python dev/local_panel.py
```

Open the printed localhost URL. Click **Feed cat** and watch the row and progress count change after the next frame arrives. The browser displays the 1872 × 1404 packed grayscale frame and uses the touch regions supplied by Tesserae. The widget reads and completes two synthetic recurring tasks in a fixed-day fixture. Each launch creates a temporary Tesserae data directory and a fresh device identity. Press Ctrl-C and rerun after editing Python or widget JavaScript to reload the checkouts and reset the tasks.

For an automated check with the real browser capture, run:

```sh
../tesserae/.venv/bin/python dev/local_panel.py --check
```

The check renders with Chrome, fetches the device frame and manifest, clicks an open row in the simulator, and waits for a different frame with one remaining touch target. It uses the standard Mac Google Chrome installation when available. You can also set `TESSERAE_CHROMIUM_PATH` to another Chromium executable. Final device checks cover touch wake, physical alignment, e-ink refresh and Wi-Fi reconnects. A disposable Todoist project can confirm live API behavior separately.

### Use your Todoist account locally

Copy your personal API token from **Settings → Integrations → Developer** in the Todoist web app. Start a read-only preview from the widget checkout and paste the token at the hidden Terminal prompt. [Todoist developer guide](https://developer.todoist.com/)

```sh
../tesserae/.venv/bin/python dev/local_panel.py --live
```

Open the localhost URL printed in Terminal. The initial checklist uses the current day and the `today | overdue` filter. To try a real completion, create a project named **Tesserae Test** with a task due today, stop the preview with Ctrl-C, and run:

```sh
../tesserae/.venv/bin/python dev/local_panel.py --live --filter '#Tesserae Test' --allow-complete
```

A click now completes the task in Todoist. Ctrl-C removes the simulator's temporary data directory. Completions persist in your account. Restart the simulator to fetch changes you made directly in Todoist.

## Install

Settings → Widgets → Browse community widgets → Install.

## Folders shipped

- `todoist_tasks`

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).

## Testers wanted

This widget shipped built against the Todoist API docs but hasn't been exercised with a live token yet (the author doesn't use Todoist). If you install it, please [open an issue](https://github.com/dmellok/tesserae-widget-todoist/issues) with what worked or broke — especially which API version answered (unified v1 vs REST v2 fallback) and any filter queries that misbehave.
