#!/usr/bin/env python3
"""Compact Notion + Calendar + Pipeline CLI helpers for AI agent ops."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_NAME = os.environ.get("FAST_TZ", "UTC")
TZ = ZoneInfo(TZ_NAME)
BB_FALLBACK = "/Applications/bb.app/Contents/Resources/app.asar.unpacked/node_modules/bb-app/host-daemon/dist/bb"
TASKS_DS_ID = os.environ.get("NOTION_TASKS_DS_ID", "")
OPEN_VIEW = os.environ.get("NOTION_OPEN_VIEW", "")

PROP_TITLE = os.environ.get("NOTION_PROP_TITLE", "Task")
PROP_WHEN = os.environ.get("NOTION_PROP_WHEN", "When")
PROP_PROJECT = os.environ.get("NOTION_PROP_PROJECT", "Project")
PROP_DONE = os.environ.get("NOTION_PROP_DONE", "Done")

WHEN_TODAY = os.environ.get("NOTION_WHEN_TODAY", "Today")
WHEN_WEEK = os.environ.get("NOTION_WHEN_WEEK", "This Week")
WHEN_LATER = os.environ.get("NOTION_WHEN_LATER", "Later")


def load_projects(config_path: str | None = None) -> dict[str, tuple[str, str]]:
    """Load project alias -> (notion_page_id, label) mapping from JSON config."""
    candidates = [
        config_path,
        os.environ.get("FAST_PROJECTS_CONFIG"),
        str(Path(__file__).resolve().parent / "projects.local.json"),
    ]
    for path_str in candidates:
        if not path_str:
            continue
        p = Path(path_str).expanduser()
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            out: dict[str, tuple[str, str]] = {}
            for k, v in raw.items():
                if isinstance(v, dict) and v.get("id"):
                    out[k.lower()] = (notion_id(v["id"]), str(v.get("label") or k))
                elif isinstance(v, (list, tuple)) and len(v) >= 2:
                    out[k.lower()] = (notion_id(str(v[0])), str(v[1]))
            return out
    return {}


def load_calendars() -> dict[str, str]:
    """Load calendarId -> display label map from FAST_CALENDARS_JSON."""
    raw = os.environ.get("FAST_CALENDARS_JSON", "").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def _bb() -> str:
    return os.environ.get("BB_CLI") or shutil.which("bb") or BB_FALLBACK


def _env() -> dict[str, str]:
    env = os.environ.copy()
    home = str(Path.home())
    prefix = f"{home}/.local/bin:{home}/.bun/bin:/opt/homebrew/bin:/usr/local/bin"
    env["PATH"] = prefix + ":" + env.get("PATH", "")
    return env


def run_bb(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    p = subprocess.run([_bb(), *args], capture_output=True, text=True, timeout=timeout, env=_env())
    return p.returncode, p.stdout, p.stderr


def mcp(tool: str, args: dict, timeout: int = 30) -> dict:
    rc, out, err = run_bb(["mcp-gateway", "call", tool, "--args", json.dumps(args, ensure_ascii=False), "--json"], timeout)
    if rc != 0:
        raise RuntimeError((err or out).strip()[:240])
    data = json.loads(out)
    if data.get("isError"):
        raise RuntimeError(str(data.get("content") or data)[:240])
    return data


def notion_id(s: str) -> str:
    m = re.search(r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", s or "")
    return m.group(1).replace("-", "").lower() if m else ""


def parse_local_dt(raw: str, tz: ZoneInfo = TZ) -> dt.datetime | None:
    if not raw:
        return None
    s = raw.strip()
    if len(s) == 10:
        try:
            d = dt.date.fromisoformat(s)
            return dt.datetime(d.year, d.month, d.day, tzinfo=tz)
        except ValueError:
            return None
    try:
        v = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return v.astimezone(tz) if v.tzinfo else v.replace(tzinfo=tz)
    except ValueError:
        return None


def fetch_open_tasks(open_view: str | None = None, projects: dict[str, tuple[str, str]] | None = None) -> list[dict]:
    view_url = open_view or OPEN_VIEW
    if not view_url:
        raise ValueError("NOTION_OPEN_VIEW is not configured")
    proj_map = projects if projects is not None else load_projects()
    proj_by_id = {pid: lbl for pid, lbl in proj_map.values()}
    resp = mcp("notion__notion-query-data-sources", {"data": {"mode": "view", "view_url": view_url}})
    rows = json.loads(resp["content"][0]["text"]).get("results", [])
    out = []
    for r in rows:
        pid = notion_id(r.get(PROP_PROJECT) or "")
        st = r.get("date:Date:start") or ""
        en = r.get("date:Date:end") or ""
        out.append({
            "id": notion_id(r.get("url") or ""),
            "url": r.get("url") or "",
            "title": (r.get(PROP_TITLE) or "").strip(),
            "when": (r.get(PROP_WHEN) or "").strip(),
            "project": proj_by_id.get(pid, ""),
            "start": st,
            "end": en,
            "is_dt": bool(r.get("date:Date:is_datetime")),
            "start_dt": parse_local_dt(st),
            "end_dt": parse_local_dt(en),
            "link": r.get("userDefined:URL") or "",
        })
    return out


def fetch_calendar(days: int = 2, calendars: dict[str, str] | None = None) -> list[dict]:
    cal_map = calendars if calendars is not None else load_calendars()
    today = dt.datetime.now(TZ).date()
    end = today + dt.timedelta(days=max(0, days - 1))
    start_dt = dt.datetime(today.year, today.month, today.day, 0, 0, 0, tzinfo=TZ)
    end_dt = dt.datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=TZ)
    resp = mcp("notion__notion-calendar-list-events", {
        "timeMin": start_dt.isoformat(),
        "timeMax": end_dt.isoformat(),
        "timeZone": TZ_NAME,
    })
    sc = resp.get("structuredContent") or json.loads((resp.get("content") or [{}])[0].get("text") or "{}")
    events = []
    seen = set()
    for acc in sc.get("accounts", []):
        if acc.get("providerName") == "notion":
            continue
        for cal in acc.get("calendars", []):
            cid = cal.get("calendarId") or ""
            if cal_map and cid not in cal_map:
                continue
            for ev in cal.get("events", []):
                p = ev.get("period") or {}
                if p.get("type") == "DATE":
                    continue
                st = parse_local_dt((p.get("start") or {}).get("dateTime") or "")
                en = parse_local_dt((p.get("end") or {}).get("dateTime") or "")
                title = (ev.get("summary") or "").strip()
                if not st or not title:
                    continue
                key = (st.isoformat(), title)
                if key in seen:
                    continue
                seen.add(key)
                events.append({
                    "start": st,
                    "end": en,
                    "title": title,
                    "cal": cal_map.get(cid, cal.get("summary") or cid),
                    "id": ev.get("eventId") or "",
                })
    events.sort(key=lambda e: e["start"])
    return events


def fetch_pipeline_cards() -> list[dict]:
    rc, out, _ = run_bb(["pipeline", "all", "--json"], timeout=15)
    if rc != 0:
        return []
    data = json.loads(out)
    if "cards" in data:
        return data["cards"]
    return [c for b in data.get("boards", []) for c in b.get("cards", [])]


def _slot_props(start_str: str | None, duration_min: int, when: str | None) -> dict:
    props: dict = {}
    if start_str:
        st = parse_local_dt(start_str)
        if not st:
            raise ValueError(f"Bad datetime: {start_str} (use YYYY-MM-DDTHH:MM)")
        en = st + dt.timedelta(minutes=duration_min)
        props["date:Date:start"] = st.isoformat()
        props["date:Date:end"] = en.isoformat()
        props["date:Date:is_datetime"] = 1
        if not when:
            delta = (st.date() - dt.datetime.now(TZ).date()).days
            when = WHEN_TODAY if delta <= 0 else (WHEN_WEEK if delta <= 7 else WHEN_LATER)
    if when:
        props[PROP_WHEN] = when
    return props


def task_add(
    title: str,
    project: str = "",
    start: str | None = None,
    duration: int = 30,
    when: str | None = None,
    content: str = "",
    tasks_ds_id: str | None = None,
) -> dict:
    ds_id = tasks_ds_id or TASKS_DS_ID
    if not ds_id:
        raise ValueError("NOTION_TASKS_DS_ID is not configured")
    projects = load_projects()
    props: dict = {PROP_TITLE: title}
    if project:
        key = project.lower()
        pid = projects[key][0] if key in projects else notion_id(project)
        if not pid:
            raise ValueError(f"Unknown project '{project}'. Configured: {', '.join(projects)}")
        props[PROP_PROJECT] = json.dumps([f"https://app.notion.com/p/{pid}"])
    props.update(_slot_props(start, duration, when))
    page: dict = {"properties": props}
    if content:
        page["content"] = content
    return mcp("notion__notion-create-pages", {
        "parent": {"type": "data_source_id", "data_source_id": ds_id},
        "pages": [page],
        "allow_async": False,
    })


def resolve_task(id_or_query: str) -> tuple[str, str]:
    nid = notion_id(id_or_query)
    if nid:
        return nid, id_or_query
    q = id_or_query.lower()
    hits = [t for t in fetch_open_tasks() if q in t["title"].lower()]
    if len(hits) == 1:
        return hits[0]["id"], hits[0]["title"]
    if not hits:
        raise ValueError(f"No open Notion task matches '{id_or_query}'")
    lines = "\n".join(f"  - {h['id'][:8]} {h['title']}" for h in hits[:6])
    raise ValueError(f"Ambiguous ({len(hits)} matches), pass page ID:\n{lines}")


def task_done(id_or_query: str) -> tuple[str, str]:
    pid, title = resolve_task(id_or_query)
    mcp("notion__notion-update-page", {
        "page_id": pid,
        "command": "update_properties",
        "properties": {PROP_DONE: "__YES__"},
    })
    return pid, title


def task_move(
    id_or_query: str,
    start: str | None = None,
    duration: int = 30,
    when: str | None = None,
) -> tuple[str, str]:
    pid, title = resolve_task(id_or_query)
    props = _slot_props(start, duration, when)
    if not props:
        raise ValueError("Pass --start and/or --when")
    mcp("notion__notion-update-page", {
        "page_id": pid,
        "command": "update_properties",
        "properties": props,
    })
    return pid, title
