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
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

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
    if options.get("mode") == "checklist":
        return _fetch_checklist(options, settings, ctx=ctx)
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


Occurrence = tuple[str, str, str]  # task ID, normalized due value, timezone
Selection = tuple[str, str]


class Row(NamedTuple):
    title: str
    project: str
    checked: bool


Rows = dict[Occurrence, Row]
_lock = threading.RLock()
_cache: dict[tuple[str, Selection, str, str], tuple[float, Rows]] = {}
_commands: dict[tuple[str, Occurrence], Command] = {}
_accounts: dict[str, str] = {}
_backoff: dict[str, float] = {}
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)


@dataclass
class Command:
    uuid: str = field(default_factory=lambda: str(uuid.uuid4()))
    busy: bool = False
    confirmed: bool = False
    retry_at: float = 0.0
    confirmed_at: float = 0.0
    day: str = ""
    row: Row | None = None
    selections: set[Selection] = field(default_factory=set)


def _now() -> datetime:
    return datetime.now(UTC)


def _zone() -> tzinfo:
    from app.tz_resolve import app_timezone

    return app_timezone()


def _request(
    token: str,
    path: str,
    *,
    query: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
) -> dict[str, Any]:
    url = "https://api.todoist.com/api/v1/" + path
    if query:
        url += "?" + urlencode(query)
    request = Request(
        url,
        headers={"Authorization": "Bearer " + token},
        data=urlencode(form).encode() if form else None,
    )
    credential = hashlib.sha256(token.encode()).hexdigest()
    with _lock:
        account = _accounts.get(credential, credential)
        if time.monotonic() < _backoff.get(account, 0):
            raise ValueError("Todoist backoff")
    try:
        with urlopen(request, timeout=5) as response:
            doc = json.load(response)
            if not isinstance(doc, dict):
                raise ValueError("Invalid Todoist response")
            return doc
    except HTTPError as exc:
        if exc.code == 429:
            raw = exc.headers.get("Retry-After", "60")
            try:
                delay: float = int(raw)
            except ValueError:
                try:
                    delay = (parsedate_to_datetime(raw) - _now()).total_seconds()
                except (TypeError, ValueError):
                    delay = 60
            with _lock:
                _backoff[account] = max(_backoff.get(account, 0), time.monotonic() + max(1, delay))
        raise


def _pages(token: str, path: str, params: dict[str, str], field: str) -> Iterator[dict[str, Any]]:
    seen = set()
    while True:
        doc = _request(token, path, query=params)
        if (
            not isinstance(doc, dict)
            or not isinstance(doc.get(field), list)
            or "next_cursor" not in doc
        ):
            raise ValueError("Incomplete task page")
        yield from doc[field]
        cursor = doc["next_cursor"]
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid cursor")
        seen.add(cursor)
        params = {**params, "cursor": cursor}


def _selection(options: dict[str, Any]) -> Selection:
    project = str(options.get("project_id") or "").strip()
    query = str(options.get("filter") or "").strip()
    return ("project_id", project) if project else ("query", query or "today | overdue")


def _window(zone: tzinfo) -> tuple[datetime, datetime]:
    start = datetime.combine(_now().astimezone(zone).date(), datetime.min.time(), zone)
    return start, start + timedelta(days=1)


def _row(
    item: dict[str, Any], zone: tzinfo | None
) -> tuple[Occurrence, tuple[str, str, date | None]]:
    task = item["id"]
    project = item["project_id"]
    title = item["content"]
    if not all(isinstance(v, str) and v for v in (task, project, title)):
        raise ValueError("Incomplete task")
    due = item["due"]
    value, tz = (
        (due.get("datetime") or due["date"], due.get("timezone")) if due is not None else ("", None)
    )
    day = None
    if due is not None and (not isinstance(value, str) or not value):
        raise ValueError("Invalid due date")
    if value:
        if len(value) == 10:
            day = date.fromisoformat(value)
        else:
            dt = datetime.fromisoformat(value)
            if tz and dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo(tz))
            day = dt.astimezone(zone).date() if dt.tzinfo else dt.date()
            value = dt.astimezone(UTC).isoformat() if dt.tzinfo else dt.isoformat()
    return (task, value, tz or ""), (title, project, day)


def _read(token: str, selection: Selection, start: datetime, end: datetime) -> Rows:
    field, choice = selection
    history_query = {
        "project_id" if field == "project_id" else "filter_query": choice,
        "since": start.astimezone(UTC).isoformat(),
        "until": end.astimezone(UTC).isoformat(),
    }
    rows = {}
    for item in _pages(token, "tasks/completed/by_completion_date", history_query, "items"):
        occurrence, (title, project, _) = _row(item, start.tzinfo)
        completed = datetime.fromisoformat(item["completed_at"])
        if start <= completed < end and (field != "project_id" or project == choice):
            rows[occurrence] = Row(title, project, True)
    path = "tasks" if field == "project_id" else "tasks/filter"
    for item in _pages(token, path, {field: choice}, "results"):
        occurrence, (title, project, day) = _row(item, start.tzinfo)
        if field == "project_id" and project != choice:
            raise ValueError("Invalid project response")
        if (
            not item.get("checked")
            and not item.get("completed_at")
            and not item.get("is_deleted")
            and (day is None or day <= start.date())
        ):
            rows[occurrence] = Row(title, project, False)
    return rows


def _account(token: str) -> str:
    credential = hashlib.sha256(token.encode()).hexdigest()
    with _lock:
        if credential not in _accounts:
            account = _request(token, "user")["id"]
            if not isinstance(account, str) or not account:
                raise ValueError("Missing account identity")
            _accounts[credential] = account
        return _accounts[credential]


def _fetch_checklist(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    token = settings.get("api_token") or ""
    if not token:
        return {"error": "Configure the Todoist token"}
    try:
        selection = _selection(options)
        start, end = _window(_zone())
        key = (_account(token), selection, start.date().isoformat(), str(start.tzinfo))
        stale = False
        with _lock:
            for expired in [k for k in _cache if k[2] != key[2] and k[3] == key[3]]:
                del _cache[expired]
            cached = _cache.get(key)
            if not cached or ctx.get("fresh") or time.monotonic() - cached[0] >= 1:
                try:
                    rows = _read(token, selection, start, end)
                except _READ_ERRORS:
                    if not cached:
                        raise
                    rows = cached[1]
                    stale = True
                else:
                    _cache[key] = time.monotonic(), rows
            else:
                rows = cached[1]
            rows = dict(rows)
            for (account, occurrence), command in _commands.items():
                if (
                    account != key[0]
                    or command.day != key[2]
                    or selection not in command.selections
                    or command.row is None
                ):
                    continue
                # Bridge the short interval between a confirmed Sync reply and history.
                observed = rows.get(occurrence)
                if observed and (observed.checked or time.monotonic() - command.confirmed_at >= 60):
                    command.selections.discard(selection)
                else:
                    rows[occurrence] = command.row._replace(checked=True)
        visible = []
        limit = max(1, min(32, int(options.get("limit") or 8)))
        for occurrence, (title, project, checked) in sorted(rows.items())[:limit]:
            row = {"title": title, "checked": checked}
            bind = ctx.get("bind_action")
            with _lock:
                previous = _commands.get((key[0], occurrence))
                executable = previous is None or not previous.confirmed
            if (
                bind
                and options.get("allow_complete") is True
                and not checked
                and not stale
                and executable
            ):
                row["ref"] = bind(
                    "complete",
                    {
                        "account": key[0],
                        "selection": selection,
                        "day": key[2],
                        "zone": key[3],
                        "occurrence": occurrence,
                        "project": project,
                    },
                )
            visible.append(row)
        return {
            "rows": visible,
            "total": len(rows),
            "done": sum(v.checked for v in rows.values()),
            "stale": stale,
            "next_change_at": end.timestamp(),
        }
    except _READ_ERRORS:
        return {"error": "Checklist unavailable"}


def handle_action(
    name: str,
    payload: dict[str, Any],
    *,
    options: dict[str, Any],
    settings: dict[str, Any],
    ctx: dict[str, Any],
) -> bool | Literal["refresh"]:
    if (
        name != "complete"
        or options.get("mode") != "checklist"
        or options.get("allow_complete") is not True
    ):
        return False
    token = settings.get("api_token") or ""
    if not token:
        return False
    account = _account(token)
    selection = _selection(options)
    start, end = _window(_zone())
    if (
        payload["account"] != account
        or tuple(payload["selection"]) != selection
        or payload["day"] != start.date().isoformat()
        or payload["zone"] != str(start.tzinfo)
    ):
        return False
    task, due, zone = payload["occurrence"]
    occurrence = (task, due, zone)
    key = account, occurrence
    with _lock:
        command = _commands.get(key)
        if command is None:
            command = _commands[key] = Command()
        if (
            command.busy
            or command.confirmed
            or time.monotonic() < max(command.retry_at, _backoff.get(account, 0))
        ):
            return False
        command.busy = True
    try:
        rows = _read(token, selection, start, end)
        row = rows.get(occurrence)
        if not row or row.project != payload["project"] or row.checked or _now() >= end:
            return "refresh"
        if occurrence not in sorted(rows)[: max(1, min(32, int(options.get("limit") or 8)))]:
            return "refresh"
        with _lock:
            command.selections = {
                k[1]
                for k, (_, snapshot) in _cache.items()
                if k[0] == account and k[2] == payload["day"] and occurrence in snapshot
            }
            command.selections.add(selection)
        close = {"type": "item_close", "uuid": command.uuid, "args": {"id": occurrence[0]}}
        if _now() >= end:
            return False
        reply = _request(token, "sync", form={"commands": json.dumps([close])})
        status = reply["sync_status"][command.uuid]
        if status != "ok":
            raise ValueError("Sync command failed")
        with _lock:
            command.day = payload["day"]
            command.confirmed = True
            command.confirmed_at = time.monotonic()
            command.row = row
        return True
    except _READ_ERRORS:
        # A timeout may follow a successful write. The next tap must verify
        # the occurrence again and reuse the original UUID.
        with _lock:
            command.retry_at = time.monotonic() + 2
        return "refresh"
    finally:
        with _lock:
            for cached in [k for k in _cache if k[0] == account]:
                del _cache[cached]
            command.busy = False
