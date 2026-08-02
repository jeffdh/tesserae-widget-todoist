"""todoist_tasks — tasks from the Todoist API (personal API token).

Runs on the Tesserae side, never the client. Returns a JSON-serialisable
dict, or {"error": "friendly message"}; never raises — helpers hand back
``(value, error)`` tuples so the failure path stays a plain return.

Talks to the unified API v1 (https://api.todoist.com/api/v1, the current
one) and transparently falls back to REST v2 paths if v1 ever answers
404/410 — both live on the same host. Tasks come from the filter endpoint
(v1: /tasks/filter?query=…, v2: /tasks?filter=…) so the cell option accepts
any Todoist filter query: "today | overdue", "#Work", "p1", "7 days", ….

Caches in ctx["data_dir"]:
  result_<slug>.json    assembled payload (TTL = refresh_min)
  projects.json         id → project-name map (TTL 1 h)
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

API_V1 = "https://api.todoist.com/api/v1"
API_V2 = "https://api.todoist.com/rest/v2"
USER_AGENT = "tesserae/0.1 (+todoist_tasks)"
HTTP_TIMEOUT_S = 10
PROJECTS_TTL_S = 3600
PAGE_LIMIT = 200

ERR_NO_TOKEN = (
    "Add your Todoist API token in the widget settings "
    "(Todoist → Settings → Integrations → Developer → API token)."
)
ERR_BAD_TOKEN = "Todoist rejected the API token — copy it again from Settings → Integrations."


def _http_json(url: str, token: str) -> tuple[Any | None, int, str | None]:
    """GET url with a Bearer token → (parsed, status, friendly_error)."""
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.status, None
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            return None, err.code, ERR_BAD_TOKEN
        if err.code == 400:
            return None, err.code, "Todoist rejected the filter query — check its syntax."
        return None, err.code, f"Todoist returned HTTP {err.code}."
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None, 0, "Couldn't reach Todoist right now."


def _results(payload: Any) -> list[dict[str, Any]]:
    """Normalise v1 ({"results": [...]}) and v2 (bare [...]) response shapes."""
    if isinstance(payload, dict):
        items = payload.get("results")
        return items if isinstance(items, list) else []
    return payload if isinstance(payload, list) else []


def _get_with_fallback(
    token: str, v1_url: str, v2_url: str
) -> tuple[list[dict[str, Any]] | None, str | None]:
    payload, status, err = _http_json(v1_url, token)
    if payload is not None:
        return _results(payload), None
    if status in (404, 410):  # v1 path gone/absent → try the legacy REST v2 path
        payload, _status, err = _http_json(v2_url, token)
        if payload is not None:
            return _results(payload), None
    return None, err


def _fetch_tasks(token: str, filter_query: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    q1 = urllib.parse.urlencode({"query": filter_query, "limit": str(PAGE_LIMIT)})
    q2 = urllib.parse.urlencode({"filter": filter_query})
    return _get_with_fallback(token, f"{API_V1}/tasks/filter?{q1}", f"{API_V2}/tasks?{q2}")


def _fetch_projects(token: str, data_dir: Path) -> dict[str, str]:
    """id → name map, cached 1 h. Best-effort: {} on any failure."""
    cache = data_dir / "projects.json"
    with contextlib.suppress(OSError, json.JSONDecodeError):
        if cache.exists() and time.time() - cache.stat().st_mtime < PROJECTS_TTL_S:
            loaded = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    q = urllib.parse.urlencode({"limit": str(PAGE_LIMIT)})
    projects, err = _get_with_fallback(token, f"{API_V1}/projects?{q}", f"{API_V2}/projects")
    if err or projects is None:
        return {}
    names = {str(p.get("id")): str(p.get("name") or "") for p in projects if p.get("id")}
    with contextlib.suppress(OSError):
        cache.write_text(json.dumps(names), encoding="utf-8")
    return names


# ----- task normalisation ---------------------------------------------


def _due_parts(task: dict[str, Any]) -> tuple[str, str, bool, bool]:
    """(date 'YYYY-MM-DD', display string, has_time, recurring)."""
    due = task.get("due") or {}
    if not isinstance(due, dict):
        return "", "", False, False
    d = str(due.get("date") or "")
    display = str(due.get("string") or "") or d
    has_time = "T" in d or bool(due.get("datetime"))
    return d[:10], display, has_time, bool(due.get("is_recurring"))


def _norm_task(task: dict[str, Any], projects: dict[str, str], today: str) -> dict[str, Any] | None:
    if task.get("checked") or task.get("is_deleted") or task.get("completed_at"):
        return None
    due_date, due_display, has_time, recurring = _due_parts(task)
    try:
        priority = int(task.get("priority") or 1)
    except (TypeError, ValueError):
        priority = 1
    return {
        "content": str(task.get("content") or ""),
        "priority": min(max(priority, 1), 4),  # 4 = Todoist P1 (most urgent)
        "due_date": due_date,
        "due": due_display,
        "has_time": has_time,
        "recurring": recurring,
        "overdue": bool(due_date) and due_date < today,
        "today": due_date == today,
        "project": projects.get(str(task.get("project_id") or ""), ""),
        "labels": [str(x) for x in (task.get("labels") or [])],
    }


def _sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        0 if item["overdue"] else 1,
        item["due_date"] or "9999-12-31",
        -item["priority"],
        item["content"].lower(),
    )


# ----- plugin contract ------------------------------------------------


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    token = (settings.get("api_token") or "").strip()
    filter_query = str(options.get("filter") or "").strip() or "today | overdue"
    title = str(options.get("title") or "").strip() or "Todoist"
    try:
        limit = max(1, int(options.get("limit", 8)))
    except (TypeError, ValueError):
        limit = 8
    try:
        refresh_min = max(1, int(options.get("refresh_min", 15)))
    except (TypeError, ValueError):
        refresh_min = 15

    if not token:
        return {"error": ERR_NO_TOKEN, "title": title}

    data_dir = Path(ctx.get("data_dir") or ".")
    data_dir.mkdir(parents=True, exist_ok=True)
    slug = hashlib.sha1(f"{filter_query}|{limit}".encode()).hexdigest()[:12]
    result_path = data_dir / f"result_{slug}.json"

    now = int(time.time())
    if result_path.exists() and now - int(result_path.stat().st_mtime) < refresh_min * 60:
        with contextlib.suppress(OSError, json.JSONDecodeError):
            cached = json.loads(result_path.read_text(encoding="utf-8"))
            cached["title"] = title
            return cached  # type: ignore[no-any-return]

    tasks, err = _fetch_tasks(token, filter_query)
    if err or tasks is None:
        return {"error": err or "Couldn't load Todoist right now.", "title": title}

    projects = _fetch_projects(token, data_dir)
    today = date.today().isoformat()
    items = [t for raw in tasks if (t := _norm_task(raw, projects, today))]
    items.sort(key=_sort_key)

    result = {
        "title": title,
        "filter": filter_query,
        "items": items[:limit],
        "total": len(items),
        "shown": min(len(items), limit),
        "overdue_count": sum(1 for t in items if t["overdue"]),
        "today_count": sum(1 for t in items if t["today"]),
        "empty": not items,
        "fetched_at": now,
        "date": datetime.now().strftime("%Y-%m-%d"),
    }
    with contextlib.suppress(OSError):
        result_path.write_text(json.dumps(result), encoding="utf-8")
    return result
