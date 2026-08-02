"""Offline smoke tests for todoist_tasks (no network)."""

from __future__ import annotations

import server

V1_TASKS = {
    "results": [
        {
            "id": "1",
            "content": "Overdue chore",
            "priority": 3,
            "project_id": "p1",
            "due": {"date": "2000-01-01", "string": "Jan 1", "is_recurring": False},
        },
        {
            "id": "2",
            "content": "No due date",
            "priority": 1,
            "project_id": "p2",
            "due": None,
        },
        {
            "id": "3",
            "content": "Done already",
            "priority": 4,
            "checked": True,
            "due": None,
        },
        {
            "id": "4",
            "content": "Urgent someday",
            "priority": 4,
            "project_id": "p1",
            "due": None,
        },
    ]
}
V1_PROJECTS = {"results": [{"id": "p1", "name": "Life admin"}, {"id": "p2", "name": "Home"}]}


def test_no_token_friendly_error():
    out = server.fetch({}, {}, ctx={})
    assert "API token" in out["error"]


def test_results_normalises_both_shapes():
    assert server._results({"results": [1, 2]}) == [1, 2]
    assert server._results([3]) == [3]
    assert server._results("junk") == []


def test_fetch_assembles_sorted_payload(tmp_path, monkeypatch):
    def fake_http(url, token):
        assert token == "tok"
        if "/tasks/filter" in url:
            return V1_TASKS, 200, None
        if "/projects" in url:
            return V1_PROJECTS, 200, None
        raise AssertionError(url)

    monkeypatch.setattr(server, "_http_json", fake_http)
    out = server.fetch(
        {"filter": "today | overdue", "limit": 8},
        {"api_token": "tok"},
        ctx={"data_dir": str(tmp_path)},
    )
    assert "error" not in out
    contents = [t["content"] for t in out["items"]]
    # checked task dropped; overdue first; then priority desc
    assert contents == ["Overdue chore", "Urgent someday", "No due date"]
    assert out["total"] == 3
    assert out["overdue_count"] == 1
    assert out["items"][0]["overdue"] is True
    assert out["items"][0]["project"] == "Life admin"


def test_v2_fallback_on_v1_404(tmp_path, monkeypatch):
    calls = []

    def fake_http(url, token):
        calls.append(url)
        if "/api/v1/" in url:
            return None, 404, "Todoist returned HTTP 404."
        if "/rest/v2/tasks" in url:
            return [{"id": "9", "content": "From v2", "priority": 2, "due": None}], 200, None
        if "/rest/v2/projects" in url:
            return [], 200, None
        raise AssertionError(url)

    monkeypatch.setattr(server, "_http_json", fake_http)
    out = server.fetch({}, {"api_token": "tok"}, ctx={"data_dir": str(tmp_path)})
    assert [t["content"] for t in out["items"]] == ["From v2"]
    assert any("/rest/v2/tasks" in u for u in calls)


def test_bad_token_surfaces(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_http_json", lambda url, token: (None, 401, server.ERR_BAD_TOKEN))
    out = server.fetch({}, {"api_token": "bad"}, ctx={"data_dir": str(tmp_path)})
    assert out["error"] == server.ERR_BAD_TOKEN


def test_result_cache_respected(tmp_path, monkeypatch):
    def fake_http(url, token):
        if "/tasks/filter" in url:
            return V1_TASKS, 200, None
        return {"results": []}, 200, None

    monkeypatch.setattr(server, "_http_json", fake_http)
    ctx = {"data_dir": str(tmp_path)}
    first = server.fetch({}, {"api_token": "tok"}, ctx=ctx)
    assert first["total"] == 3

    def boom(url, token):
        raise AssertionError("should have served from cache")

    monkeypatch.setattr(server, "_http_json", boom)
    second = server.fetch({"title": "Renamed"}, {"api_token": "tok"}, ctx=ctx)
    assert second["total"] == 3
    assert second["title"] == "Renamed"
