import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from app.plugin_loader import _import_server_module


class Todoist:
    """Synthetic wire fixtures. A second close of a daily task advances a second day."""

    def __init__(self):
        self.active = [
            {
                "id": "daily",
                "content": "Feed cat",
                "project_id": "chores",
                "due": {"date": "2026-12-04"},
            }
        ]
        self.history = []
        self.calls = []
        self.commands = []
        self.accepted = set()
        self.failure = None
        self.page_size = 1

    def open(self, req, timeout):
        url = urlsplit(req.full_url)
        path = url.path.removeprefix("/api/v1/")
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.calls.append((path, params))
        if callable(self.failure):
            self.failure(path)
        if path == "user":
            return io.BytesIO(b'{"id":"fixture-account"}')
        if path == "sync":
            assert req.get_method() == "POST"
            (command,) = json.loads(parse_qs(req.data.decode())["commands"][0])
            assert command["type"] == "item_close"
            self.commands.append(command)
            uid = command["uuid"]
            if self.failure == "before":
                raise TimeoutError()
            if self.failure == "failed-command":
                return io.BytesIO(json.dumps({"sync_status": {uid: {"error_code": 42}}}).encode())
            if self.failure == "malformed":
                return io.BytesIO(b'{"sync_status":{}}')
            if uid not in self.accepted:
                self.accepted.add(uid)
                task = next(t for t in self.active if t["id"] == command["args"]["id"])
                self.history.append({**task, "completed_at": "2026-12-04T17:00:00Z"})
                next_due = datetime.fromisoformat(task["due"]["date"]) + timedelta(days=1)
                task["due"] = {"date": next_due.date().isoformat()}
            if self.failure == "after":
                raise TimeoutError()
            doc = {"sync_status": {uid: "ok"}}
        else:
            history = path == "tasks/completed/by_completion_date"
            assert history or path in {"tasks", "tasks/filter"}
            rows = self.history if history else self.active
            start = int(params.get("cursor", 0))
            stop = start + self.page_size
            doc = {
                "items" if history else "results": rows[start:stop],
                "next_cursor": str(stop) if stop < len(rows) else None,
            }
        return io.BytesIO(json.dumps(doc).encode())


@pytest.fixture
def fixture(monkeypatch):
    api = _import_server_module("todoist_tasks", Path(__file__).resolve().parents[1] / "server.py")
    mock = Todoist()
    clock = SimpleNamespace(now=datetime(2026, 12, 4, 18, tzinfo=UTC), tick=1000.0)
    monkeypatch.setattr(api, "_now", lambda: clock.now)
    monkeypatch.setattr(api, "time", SimpleNamespace(monotonic=lambda: clock.tick))
    monkeypatch.setattr(api, "_zone", lambda: ZoneInfo("America/Los_Angeles"))
    monkeypatch.setattr(api, "urlopen", mock.open)
    options = {"project_id": "chores", "mode": "checklist", "allow_complete": True, "limit": 8}
    settings = {"api_token": "synthetic"}

    def fetch(opts=None, fresh=True):
        return api.fetch(
            opts or options, settings, ctx={"fresh": fresh, "bind_action": lambda _, p: p}
        )

    def close(payload, opts=None):
        return api.handle_action(
            "complete", payload, options=opts or options, settings=settings, ctx={}
        )

    return SimpleNamespace(
        api=api, mock=mock, clock=clock, fetch=fetch, close=close, options=options
    )


@pytest.mark.parametrize("lost", [False, True])
def test_two_columns_double_tap_lost_response(fixture, lost):
    f = fixture
    project = f.fetch()["rows"][0]["ref"]
    other = {"filter": "#Chores & today", "mode": "checklist", "allow_complete": True}
    filtered = f.fetch(other)["rows"][0]["ref"]
    f.mock.failure = "after" if lost else None
    assert f.close(project) == ("refresh" if lost else True)
    f.clock.tick += 10
    assert f.close(filtered, other) is not True
    assert len(f.mock.commands) == 1
    assert f.mock.active[0]["due"]["date"] == "2026-12-05"
    assert f.fetch(other)["done"] == 1
    assert all("ref" not in r for r in f.fetch()["rows"])


def test_inflight_reserved_across_devices(fixture):
    f = fixture
    payload = f.fetch()["rows"][0]["ref"]
    waiting, release = Event(), Event()

    def pause(path):
        if path == "sync":
            waiting.set()
            assert release.wait(3)

    f.mock.failure = pause
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(f.close, payload)
        assert waiting.wait(3)
        try:
            assert pool.submit(f.close, payload).result(timeout=1) is False
        finally:
            release.set()
        assert first.result() is True
    assert len(f.mock.commands) == 1


@pytest.mark.parametrize("failure", ["before", "malformed", "failed-command"])
def test_retry_checks_state_and_reuses_command(fixture, failure):
    f = fixture
    payload = f.fetch()["rows"][0]["ref"]
    f.mock.failure = failure
    assert f.close(payload) == "refresh"
    assert f.fetch()["done"] == 0
    assert f.close(payload) is False
    f.clock.tick += 3
    f.mock.failure = None
    assert f.close(f.fetch()["rows"][0]["ref"]) is True
    assert len({c["uuid"] for c in f.mock.commands}) == 1
    assert f.mock.active[0]["due"]["date"] == "2026-12-05"


def test_same_title_replacement_and_date_change(fixture):
    f = fixture
    payload = f.fetch()["rows"][0]["ref"]
    f.mock.active[0]["id"] = "replacement"
    assert f.close(payload) == "refresh"
    new = f.fetch()["rows"][0]["ref"]
    f.clock.now += timedelta(days=1)
    assert f.close(new) is False
    assert f.mock.commands == []


def test_confirmation_then_history_then_external_undo(fixture):
    f = fixture
    assert f.close(f.fetch()["rows"][0]["ref"]) is True
    history = f.mock.history.pop()
    assert f.fetch()["done"] == 1
    f.mock.history.append(history)
    assert f.fetch()["done"] == 1
    f.mock.history.clear()
    f.mock.active[0]["due"] = {"date": "2026-12-04"}
    assert f.fetch()["done"] == 0


@pytest.mark.parametrize(("month", "day", "hours"), [(3, 8, 23), (11, 1, 25)])
def test_midnight_dst_and_due_types(fixture, month, day, hours):
    f = fixture
    f.clock.now = datetime(2026, month, day, 15, tzinfo=UTC)
    result = f.fetch()
    params = next(params for path, params in f.mock.calls if path.endswith("by_completion_date"))
    start, end = map(datetime.fromisoformat, [params["since"], params["until"]])
    assert (end - start).total_seconds() == hours * 3600
    assert result["next_change_at"] == end.timestamp()
    task = f.mock.active[0]
    values = [
        {"date": "2026-12-04"},
        {"date": "2026-12-04T00:15:00"},
        {"date": "2026-12-04T00:15:00Z", "timezone": "UTC"},
    ]
    rows = [f.api._row({**task, "due": due}, f.api._zone()) for due in values]
    assert len({key for key, _ in rows}) == 3
    assert rows[-1][1][2].day == 3


def test_full_counts_pagination_stable_order_partial_and_rollover(fixture):
    f = fixture
    f.options["limit"] = 2
    task = f.mock.active[0]
    f.mock.active += [{**task, "id": "b", "content": "B"}, {**task, "id": "a", "content": "A"}]
    f.mock.history += [
        {**task, "id": str(n), "completed_at": "2026-12-04T08:01:00Z"} for n in (1, 2)
    ]
    result = f.fetch()
    assert (result["total"], result["done"], len(result["rows"])) == (5, 2, 2)
    assert sum("cursor" in params for _, params in f.mock.calls) == 3
    calls = len(f.mock.calls)
    assert f.fetch(fresh=False) == result and len(f.mock.calls) == calls

    def partial(path):
        if f.mock.calls[-1][1].get("cursor"):
            raise ValueError("malformed page")

    f.mock.failure = partial
    stale = f.fetch()
    assert stale["stale"] and stale["total"] == 5 and not any("ref" in row for row in stale["rows"])
    f.clock.now += timedelta(days=1)
    assert "error" in f.fetch()


@pytest.mark.parametrize("code", [401, 403, 429])
def test_transport_errors_and_retry_after(fixture, code):
    f = fixture
    payload = f.fetch()["rows"][0]["ref"]

    def fail(path):
        if path == "sync":
            raise HTTPError("fixture", code, "unavailable", {"Retry-After": "30"}, None)

    f.mock.failure = fail
    assert f.close(payload) == "refresh"
    f.mock.failure = None
    f.clock.tick += 3
    if code == 429:
        assert f.close(payload) is False
        f.clock.tick += 30
    assert f.close(payload) is True


def test_move_without_history_does_not_mark_complete(fixture):
    f = fixture
    payload = f.fetch()["rows"][0]["ref"]
    f.mock.active[0]["due"] = {"date": "2026-12-05"}
    assert f.close(payload) == "refresh"
    assert f.fetch()["total"] == 0
    assert not f.mock.commands


@pytest.mark.parametrize("scenario", ["double-tap", "lost-response", "replacement"])
def test_authenticated_device_reports_leave_next_recurrence_open(
    tmp_path, monkeypatch, scenario, caplog
):
    """Run discovery, a two-column push, v2 manifest delivery, tap and reconcile."""
    import html
    import re

    from PIL import Image

    from app.main import create_app
    from app.state.page_store import Page

    source = Path(__file__).resolve().parents[1]
    (tmp_path / "marketplace").mkdir()
    (tmp_path / "marketplace/todoist_tasks").symlink_to(source)
    app = create_app(testing=False, data_root=tmp_path)
    app.config["TESTING"] = True
    client = app.test_client()
    client.post("/setup", data={"password": "fixture-only", "password_confirm": "fixture-only"})
    code = app.config["PAIRING_STORE"].issue(note="fixture").code
    registered = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "kitchen", "kind": "esp32_client", "panel_w": 800, "panel_h": 480},
    )
    headers = {"Authorization": "Bearer " + registered.json["device_token"]}
    base = "/api/v1/device/kitchen"
    assert (
        client.post(base + "/status", headers=headers, json={"proto": {"v": 2}}).status_code == 200
    )
    plugin = app.config["PLUGIN_REGISTRY"].get("todoist_tasks")
    settings = app.config["SETTINGS_STORE"]
    settings.update_for_namespace(
        "plugins", plugin.id, {"api_token": "fixture-only-secret"}, plugin.manifest["settings"]
    )
    settings.update_section("app", {"timezone": "America/Los_Angeles"})
    now = datetime(2026, 12, 4, 18, tzinfo=UTC)
    monkeypatch.setattr(plugin.server_module, "_now", lambda: now)
    clock = SimpleNamespace(tick=1000.0)
    monkeypatch.setattr(plugin.server_module, "time", SimpleNamespace(monotonic=lambda: clock.tick))
    mock = Todoist()
    mock.active[0]["id"] = "private-occurrence"
    lost = scenario == "lost-response"
    mock.failure = "after" if lost else None
    monkeypatch.setattr(plugin.server_module, "urlopen", mock.open)
    app.config["PAGE_STORE"].save(
        Page.model_validate(
            {
                "id": "chores",
                "name": "Chores",
                "device_id": "kitchen",
                "cells": [
                    {
                        "id": str(i),
                        "x": 400 * i,
                        "y": 0,
                        "w": 400,
                        "h": 480,
                        "plugin": plugin.id,
                        "options": {**selection, "mode": "checklist", "allow_complete": True},
                    }
                    for i, selection in enumerate([{"project_id": "chores"}, {"filter": "#Chores"}])
                ],
            }
        )
    )

    def capture(*args, **kwargs):
        response = client.get("/compose/chores?for_push=1&w=800&h=480")
        body = response.get_data(as_text=True)
        assert "private-occurrence" not in body and "fixture-only-secret" not in body
        data = [json.loads(html.unescape(s)) for s in re.findall("data-data='([^']+)'", body)]
        snapshots = re.findall('data-action-snapshot="([^"]+)"', body)
        assert len(data) == len(snapshots) == 2
        rows = [
            {
                "x": i * 400,
                "y": 100,
                "w": 400,
                "h": 50,
                "cell": str(i),
                "row": row["ref"],
                "snapshot": snapshots[i],
            }
            for i, column in enumerate(data)
            for row in column["rows"]
            if row.get("ref")
        ]
        out = io.BytesIO()
        Image.new("RGB", (800, 480), "white" if not data[0]["done"] else "gray").save(
            out, format="PNG"
        )
        return out.getvalue(), {"regions": rows, "slots": []}

    monkeypatch.setattr("app.push.capture_composed", capture)
    pm = app.config["PUSH_MANAGER"]
    assert pm.push("chores", device_ids={"kitchen"}, source="test").status == "sent"
    frame = client.get(base + "/frame", headers=headers).json
    manifest = client.get(frame["manifest"]["url"], headers=headers)
    assert "private-occurrence" not in manifest.get_data(as_text=True)
    regions = manifest.json["regions"]
    assert len(regions) == 2
    # Hold the worker until both event IDs land against the same frame.
    service = app.config["BUTTON_SERVICE"]
    queued = []
    monkeypatch.setattr(service, "_spawn_reconcile", queued.append)

    def tap(i, event):
        return client.post(
            base + "/tap",
            headers=headers,
            json={
                "digest": frame["render_id"],
                "region_id": regions[i]["id"],
                "gesture": "tap",
                "event_id": event,
            },
        )

    if scenario == "replacement":
        old_id = regions[0]["id"]
        mock.active[0]["id"] = "replacement-task"
        clock.tick += 60  # The next scheduled refresh reads Todoist again.
        with app.app_context():
            pm.push("chores", device_ids={"kitchen"}, source="test")
        assert tap(0, 99).json["outcome"] == "no_action_for_region"
        assert mock.commands == []
        polled = client.get(
            base + "/frame", headers={**headers, "If-None-Match": f'"{frame["render_id"]}"'}
        )
        assert polled.status_code == 200
        assert polled.json["render_id"] == frame["render_id"]
        assert polled.json["manifest"]["digest"] != frame["manifest"]["digest"]
        frame = polled.json
        regions = client.get(frame["manifest"]["url"], headers=headers).json["regions"]
        assert regions[0]["id"] != old_id

    assert tap(0, 101).json["outcome"] == ("stale" if lost else "ok")
    assert tap(1, 102).json["outcome"] != "ok"
    assert len(mock.commands) == 1 and len(mock.accepted) == 1
    assert mock.active[0]["due"]["date"] == "2026-12-05"
    assert queued == ["kitchen"]
    with app.app_context():
        service._run_reconcile("kitchen")
    replacement = client.get(base + "/frame", headers=headers).json
    assert client.get(replacement["manifest"]["url"], headers=headers).json["regions"] == []
    assert tap(0, 103).json["outcome"] != "ok"
    assert len(mock.commands) == 1
    assert "fixture-only-secret" not in caplog.text and "private-occurrence" not in caplog.text
