"""Run a disposable E1003 and Todoist checklist using the adjacent Tesserae checkout."""

import argparse
import os
import sys
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from flask import render_template_string
from werkzeug.serving import make_server

WIDGET = Path(__file__).resolve().parents[1] / "todoist_tasks"
HOST = Path(os.environ.get("TESSERAE_CHECKOUT", WIDGET.parents[1] / "tesserae")).resolve()
sys.path[:0] = [str(HOST), str(WIDGET / "tests")]

DEVICE = "mac-panel"
BASE = "/api/v1/device/" + DEVICE
WIDTH, HEIGHT = 1872, 1404


def prepare(root, *, api_token=None, filter_query=None, allow_complete=False):
    from app.main import create_app
    from app.state.page_store import Page

    (root / "marketplace").mkdir()
    (root / "marketplace" / WIDGET.name).symlink_to(WIDGET)
    app = create_app(testing=True, data_root=root)
    app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost"]
    plugin = app.config["PLUGIN_REGISTRY"].get(WIDGET.name)
    store = app.config["SETTINGS_STORE"]
    mock = None
    if api_token is None:
        from test_checklist import Todoist

        mock = Todoist()
        mock.active.append({**mock.active[0], "id": "plants", "content": "Water the plants"})
        plugin.server_module.urlopen = mock.open
        plugin.server_module._now = lambda: datetime(2026, 12, 4, 18, tzinfo=UTC)
        store.update_section("app", {"timezone": "America/Los_Angeles"})
        api_token = "fixture"
        selection = {"project_id": "chores"}
        allow_complete = True
        panel_mode = "Sample tasks"
    else:
        selection = {"filter": filter_query or "today | overdue"}
        panel_mode = "Live Todoist · " + ("completions enabled" if allow_complete else "read-only")
    store.update_for_namespace(
        "plugins", plugin.id, {"api_token": api_token}, plugin.manifest["settings"]
    )

    @app.get("/local-panel")
    def panel():
        html = Path(__file__).with_name("panel.html").read_text()
        return render_template_string(
            html, token=token, base=BASE, width=WIDTH, height=HEIGHT, panel_mode=panel_mode
        )

    client = app.test_client()
    code = app.config["PAIRING_STORE"].issue(note="Mac simulator").code
    registered = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={
            "device_id": DEVICE,
            "kind": "seeed_reterminal_e1003",
            "panel_w": WIDTH,
            "panel_h": HEIGHT,
            "gamut": "gray_16",
        },
    )
    if registered.status_code != 201:
        raise RuntimeError(f"Panel registration failed: {registered.get_json()}")
    token = registered.json["device_token"]
    headers = {"Authorization": "Bearer " + token}
    status = client.post(BASE + "/status", headers=headers, json={"proto": {"v": 2}})
    if status.status_code != 200:
        raise RuntimeError(f"Panel status failed: {status.status_code}")
    app.config["PAGE_STORE"].save(
        Page.model_validate(
            {
                "id": "chores",
                "name": "Daily checklist",
                "device_ids": [DEVICE],
                "cells": [
                    {
                        "id": "tasks",
                        "plugin": plugin.id,
                        "x": 0,
                        "y": 0,
                        "w": WIDTH,
                        "h": HEIGHT,
                        "options": {
                            "mode": "checklist",
                            **selection,
                            "title": "Daily checklist",
                            "allow_complete": allow_complete,
                        },
                    }
                ],
            }
        )
    )

    return app, headers, mock


def check(app, headers, mock, url):
    from app.renderer import _chromium_launch_kwargs
    from playwright.sync_api import expect, sync_playwright

    client = app.test_client()

    def read_frame():
        frame = client.get(BASE + "/frame", headers=headers).json
        manifest = client.get(frame["manifest"]["url"], headers=headers).json
        return frame, manifest["regions"]

    frame, regions = read_frame()
    assert frame["format"] == "bin" and len(regions) == 2
    pixels = client.get(frame["url"]).data
    assert len(pixels) == WIDTH * HEIGHT // 2 and min(pixels) < max(pixels)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**_chromium_launch_kwargs())
        try:
            page = browser.new_page()
            page.goto(url)
            buttons = page.get_by_role("button")
            expect(buttons).to_have_count(2)
            buttons.first.click()
            expect(buttons).to_have_count(1, timeout=30000)
        finally:
            browser.close()
    updated, regions = read_frame()
    assert updated["render_id"] != frame["render_id"] and len(regions) == 1
    assert len(mock.commands) == len(mock.history) == 1
    print("Passed: E1003 frame, two touch targets, one click, refreshed checklist.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="tap one row, verify the next frame and exit",
    )
    mode.add_argument("--live", action="store_true", help="prompt for your Todoist API token")
    parser.add_argument(
        "--filter", metavar="QUERY", help="live Todoist filter (default: today | overdue)"
    )
    parser.add_argument(
        "--allow-complete",
        action="store_true",
        help="let panel taps complete real tasks in live mode",
    )
    args = parser.parse_args()
    if not args.live and (args.filter is not None or args.allow_complete):
        parser.error("--filter and --allow-complete require --live")
    api_token = None
    if args.live:
        api_token = getpass("Todoist API token (hidden): ").strip()
        if not api_token:
            parser.error("A Todoist API token is required for --live")
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if chrome.is_file():
        os.environ.setdefault("TESSERAE_CHROMIUM_PATH", str(chrome))
    os.environ["TESSERAE_HOST_IP"] = "127.0.0.1"
    with TemporaryDirectory(prefix="tesserae-panel-") as root:
        app, headers, mock = prepare(
            Path(root),
            api_token=api_token,
            filter_query=args.filter,
            allow_complete=args.allow_complete,
        )
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            port = server.server_port
            app.config["DETECTED_HTTP_PORT"] = port
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with app.app_context():
                    result = app.config["PUSH_MANAGER"].push("chores", device_ids={DEVICE})
                if result.status != "sent":
                    raise RuntimeError(f"Initial render failed: {result.error or result.status}")
                url = f"http://127.0.0.1:{port}/local-panel"
                if args.check:
                    check(app, headers, mock, url)
                else:
                    print(
                        f"Open {url}  (Ctrl-C to stop)",
                        flush=True,
                    )
                    thread.join()
            except KeyboardInterrupt:
                pass
            finally:
                server.shutdown()


if __name__ == "__main__":
    main()
