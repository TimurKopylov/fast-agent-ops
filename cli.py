#!/usr/bin/env python3
"""Unified CLI entrypoint for fast-agent-ops (Telegram socket daemon + Notion/Calendar helpers)."""
from __future__ import annotations

import argparse
import json
import sys

import fast_notion
import tgfast


def main() -> int:
    parser = argparse.ArgumentParser(description="fast-agent-ops: low-latency Telegram daemon and Notion/Calendar CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_tg = sub.add_parser("tg", help="Run a Telegram command through the persistent socket daemon")
    p_tg.add_argument("account", help="Configured account name (see TG_ACCOUNTS)")
    p_tg.add_argument("args", nargs=argparse.REMAINDER, help="Arguments passed to tg.py")

    p_ping = sub.add_parser("ping", help="Check whether the Telegram daemon is running for an account")
    p_ping.add_argument("account")

    p_stop = sub.add_parser("stop", help="Stop the Telegram daemon for an account")
    p_stop.add_argument("account")

    sub.add_parser("tasks", help="List open Notion tasks as JSON")

    p_cal = sub.add_parser("cal", help="List upcoming calendar events as JSON")
    p_cal.add_argument("--days", type=int, default=2)

    args = parser.parse_args()

    if args.cmd == "tg":
        if not args.args:
            parser.error("Provide a tg.py command after <account>")
        rc, out, err = tgfast.run_tg(args.account, args.args)
        sys.stdout.write(out)
        if err:
            sys.stderr.write(err)
        return rc

    if args.cmd == "ping":
        res = tgfast.ping(args.account)
        print(json.dumps(res or {"ok": False, "running": False}, ensure_ascii=False))
        return 0 if res else 1

    if args.cmd == "stop":
        ok = tgfast.stop(args.account)
        print(json.dumps({"ok": ok}, ensure_ascii=False))
        return 0 if ok else 1

    if args.cmd == "tasks":
        rows = fast_notion.fetch_open_tasks()
        for r in rows:
            r["start_dt"] = r["start_dt"].isoformat() if r["start_dt"] else None
            r["end_dt"] = r["end_dt"].isoformat() if r["end_dt"] else None
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "cal":
        events = fast_notion.fetch_calendar(days=args.days)
        for e in events:
            e["start"] = e["start"].isoformat() if e["start"] else None
            e["end"] = e["end"].isoformat() if e["end"] else None
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
