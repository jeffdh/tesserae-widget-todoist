import html
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from app.main import create_app
from app.state.page_store import Page


def test_two_stock_cells(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1]
    marketplace = tmp_path / "marketplace"
    marketplace.mkdir()
    (marketplace / "todoist_tasks").symlink_to(source)
    app = create_app(testing=True, data_root=tmp_path)
    plugin = app.config["PLUGIN_REGISTRY"].get("todoist_tasks")
    assert plugin is not None
    api = plugin.server_module
    monkeypatch.setattr(api, "_now", lambda: datetime(2026, 12, 4, 16, tzinfo=UTC))
    settings = app.config["SETTINGS_STORE"]
    settings.update_section("app", {"timezone": "America/Los_Angeles"})
    settings.update_for_namespace(
        "plugins", plugin.id, {"api_token": "fixture-secret"}, plugin.manifest["settings"]
    )

    def read(token, path, *, query=None):
        if path == "user":
            return {"id": "fixture-account"}
        project = query["project_id"]
        task = {
            "id": "private-task-" + project,
            "content": "Feed cat",
            "project_id": project,
            "due": {"date": "2026-12-04"},
        }
        if path == "tasks":
            if project == "A":
                task["due"] = {"date": "2026-12-05"}
            return {"results": [task], "next_cursor": None}
        return {
            "items": [dict(task, completed_at="2026-12-04T15:00:00Z")] if project == "A" else [],
            "next_cursor": None,
        }

    monkeypatch.setattr(api, "_request", read)
    app.config["PAGE_STORE"].save(
        Page.model_validate(
            {
                "id": "chores",
                "name": "Chores",
                "cells": [
                    {
                        "id": child,
                        "x": i * 400,
                        "y": 0,
                        "w": 400,
                        "h": 400,
                        "plugin": plugin.id,
                        "options": {"mode": "checklist", "project_id": child, "title": child},
                    }
                    for i, child in enumerate("AB")
                ],
            }
        )
    )
    page = app.test_client().get("/compose/chores?w=800&h=400&for_push=1")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    data = [json.loads(html.unescape(s)) for s in re.findall("data-data='([^']+)'", body)]
    assert [(d["total"], d["done"]) for d in data] == [(1, 1), (1, 0)]
    assert "private-task" not in body and "fixture-secret" not in body


def test_existing_open_tasks_placement(tmp_path, monkeypatch):
    from app.plugin_loader import _import_server_module

    path = Path(__file__).resolve().parents[1] / "server.py"
    plugin = _import_server_module("todoist_tasks", path)

    def tasks(token, query):
        assert query == "today | overdue"
        return [
            {"id": "open", "content": "Walk dog", "due": None, "project_id": "a", "priority": 2}
        ], None

    monkeypatch.setattr(plugin, "_fetch_tasks", tasks)
    monkeypatch.setattr(plugin, "_fetch_projects", lambda *args: {"a": "Chores"})
    data = plugin.fetch({}, {"api_token": "fixture-only"}, ctx={"data_dir": str(tmp_path)})
    assert data["total"] == 1 and data["overdue_count"] == 0 and data["today_count"] == 0
    assert data["items"][0]["project"] == "Chores" and data["title"] == "Todoist"
    assert "rows" not in data and "ref" not in data["items"][0]
