#!/usr/bin/env python3
"""Persistent Telegram connection daemon for one account (fast path for tg.py commands).

Without a persistent daemon, every Telegram CLI call starts Python, imports Telethon,
and performs a fresh MTProto handshake (~2s). This daemon keeps one connected client
per account and executes tg.py commands over a 0600 Unix domain socket (~0.1-0.3s).

Safety:
- Clones the auth key and entity cache into a Telethon MemorySession under a short
  fcntl.flock read, so it never locks account.session or client.lock.
- Unsupported commands (login*, status, export, transcribe) and entity misses return
  {"fallback": true} so the caller can fall back to tg.py safely.
- Mutating commands (send, edit, draft, click, rich-send, rich-edit, unschedule) are
  never auto-retried once dispatched, preventing duplicate messages.
- Socket is 0600 inside a 0700 runtime directory; auto-exits after IDLE_EXIT seconds.

Run: tgd.py <account>   (normally auto-started by tgfast.py).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

TG_ROOT = Path(os.environ.get("TG_ROOT", str(Path.home() / "telegram-user-mcp"))).expanduser()
RUN_DIR = Path(os.environ.get("TGD_RUN_DIR", str(Path(__file__).resolve().parent / ".run"))).expanduser()
IDLE_EXIT = int(os.environ.get("TGD_IDLE_EXIT", str(3 * 3600)))
FALLBACK_COMMANDS = {"login", "login-start", "login-code", "login-password", "status", "export", "transcribe"}
MUTATING = {"send", "edit", "draft", "click", "rich-send", "rich-edit", "unschedule"}


def load_accounts() -> tuple[str, ...]:
    raw = os.environ.get("TG_ACCOUNTS", "personal,work,main")
    return tuple(a.strip() for a in raw.split(",") if a.strip())


def load_blocked_chat_ids() -> set[int]:
    raw = os.environ.get("TGD_BLOCKED_CHAT_IDS", "").strip()
    if not raw:
        return set()
    out: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(abs(int(part)))
    return out


BLOCKED_CHAT_IDS = load_blocked_chat_ids()


def sock_path(account: str) -> Path:
    return RUN_DIR / f"tg-{account}.sock"


def setup_module(account: str):
    private = TG_ROOT / "accounts" / account / "private"
    os.environ["TG_PRIVATE_DIR"] = str(private)
    os.environ.setdefault("TG_OUTBOX", str(TG_ROOT / "outbox"))
    sys.path.insert(0, str(TG_ROOT / "client"))
    import tg  # noqa: E402
    return tg, private


def memory_session(private: Path):
    from telethon.crypto import AuthKey
    from telethon.sessions import MemorySession

    with (private / "client.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(f"file:{private / 'account.session'}?mode=ro", uri=True)
        try:
            dc, addr, port, key = db.execute("select dc_id, server_address, port, auth_key from sessions").fetchone()
            try:
                ents = db.execute("select id, hash, username, phone, name from entities").fetchall()
            except sqlite3.Error:
                ents = []
        finally:
            db.close()
    s = MemorySession()
    s.set_dc(dc, addr, port)
    s.auth_key = AuthKey(key)
    s._entities.update(tuple(e) for e in ents)
    return s


class Grabbed(Exception):
    def __init__(self, ns):
        self.ns = ns


def parse_argv(tg, argv: list[str]):
    """Build tg.py's own argparse tree (from its main()) and parse argv with it."""
    orig = argparse.ArgumentParser.parse_args

    def grab(self, args=None, namespace=None):
        raise Grabbed(orig(self, argv, namespace))

    old_argv = sys.argv
    argparse.ArgumentParser.parse_args = grab
    sys.argv = ["tg.py", *argv]
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            tg.main()
    except Grabbed as g:
        ns = g.ns
        if getattr(ns, "after", None) and getattr(ns, "before", None) and ns.after >= ns.before:
            return None, "--after must precede --before"
        return ns, None
    except SystemExit:
        return None, err.getvalue().strip() or "invalid arguments"
    finally:
        argparse.ArgumentParser.parse_args = orig
        sys.argv = old_argv
    return None, "parser did not run"


class Daemon:
    def __init__(self, account: str):
        self.account = account
        self.tg, self.private = setup_module(account)
        self.client = None
        self.me_id: int | None = None
        self.lock = asyncio.Lock()
        self.last_call = time.monotonic()
        self.stop_event = asyncio.Event()

    async def ensure_client(self):
        tg = self.tg
        if self.client is not None and self.client.is_connected():
            return self.client
        creds, _ = tg.load_credentials()
        c = tg.Client(
            memory_session(self.private),
            int(creds["TG_API_ID"]),
            creds["TG_API_HASH"],
            device_model=tg.DEVICE_MODEL,
            app_version="1.0",
            receive_updates=False,
            flood_sleep_threshold=0,
            request_retries=2,
            connection_retries=3,
            auto_reconnect=True,
        )
        await c.connect()
        if not await c.is_user_authorized():
            await c.disconnect()
            raise RuntimeError("not authorized")
        self.client = c
        return c

    async def dialogs_rich(self, limit: int = 60, include_archived: bool = False) -> dict:
        client = await self.ensure_client()
        if self.me_id is None:
            me = await client.get_me()
            self.me_id = int(me.id) if me else None
        blocked = load_blocked_chat_ids()
        items = []
        kwargs: dict = {"limit": max(1, min(int(limit), 200))}
        if not include_archived:
            kwargs["archived"] = False
        async for d in client.iter_dialogs(**kwargs):
            eid = int(getattr(d, "id", 0) or 0)
            if eid in blocked or abs(eid) in blocked:
                continue
            ent = d.entity
            msg = d.message
            txt = ""
            if msg is not None:
                raw_txt = getattr(msg, "message", None) or getattr(msg, "raw_text", None) or ""
                txt = " ".join(str(raw_txt).split())[:220]
                if not txt and getattr(msg, "media", None):
                    txt = f"[{type(msg.media).__name__}]"
            items.append({
                "id": eid,
                "title": d.name or "",
                "username": getattr(ent, "username", None) or "",
                "phone": getattr(ent, "phone", None) or "",
                "is_user": bool(d.is_user),
                "is_bot": bool(getattr(ent, "bot", False)),
                "is_self": bool(self.me_id and eid == self.me_id),
                "is_group": bool(d.is_group),
                "is_channel": bool(d.is_channel),
                "unread_count": int(d.unread_count or 0),
                "pinned": bool(d.pinned),
                "archived": bool(getattr(d, "archived", False)),
                "last_id": int(msg.id) if msg is not None else None,
                "last_date": msg.date.isoformat() if (msg is not None and msg.date) else "",
                "last_out": bool(getattr(msg, "out", False)) if msg is not None else None,
                "last_text": txt,
            })
        return {"ok": True, "account": self.account, "me_id": self.me_id, "dialogs": items}

    async def execute(self, argv: list[str], stdin: str | None) -> dict:
        tg = self.tg
        if not argv or argv[0] in FALLBACK_COMMANDS:
            return {"fallback": True}
        ns, perr = parse_argv(tg, argv)
        if ns is None:
            return {"rc": 2, "out": "", "err": perr}
        out, err = io.StringIO(), io.StringIO()
        rc = 0
        started = False
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO(stdin or "")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                content = None
                if ns.command in ("rich-send", "rich-edit"):
                    tg.validate_rich_target(ns)
                    content = tg.rich_content(ns)
                    if not ns.execute:
                        tg.emit(dict(
                            operation=ns.command,
                            target=ns.target,
                            dry_run=True,
                            input_type=type(content).__name__,
                            message_id=getattr(ns, "message_id", None),
                            note="Local input check only; no network or send. Repeat with --execute to send.",
                        ))
                        return {"rc": 0, "out": out.getvalue(), "err": ""}
                send_plan = tg.validate_send(ns) if ns.command == "send" else None
                client = await self.ensure_client()
                if ns.command in MUTATING:
                    await tg.resolve(client, ns.target)
                    started = True
                await tg.dispatch_command(client, ns, content, send_plan)
        except tg.errors.FloodWaitError as e:
            out.write(json.dumps(dict(error="FloodWaitError", retry_after_seconds=e.seconds)) + "\n")
            rc = 2
        except tg.errors.RPCError as e:
            out.write(json.dumps(dict(error=tg.rpc_code(e), detail="Telegram refused the request")) + "\n")
            rc = 1
        except tg.UserError as e:
            out.write(json.dumps(dict(error="UserError", detail=str(e)), ensure_ascii=False) + "\n")
            rc = 1
        except (ValueError, KeyError) as e:
            if not started and not out.getvalue().strip():
                return {"fallback": True, "reason": type(e).__name__}
            rc = 1
        except (ConnectionError, OSError, asyncio.TimeoutError, RuntimeError):
            self.client = None
            if not started and not out.getvalue().strip():
                return {"fallback": True, "reason": "connection"}
            rc = 1
        except Exception as e:  # noqa: BLE001
            out.write(json.dumps(dict(error=type(e).__name__, detail="Operation failed; credentials and request details omitted")) + "\n")
            rc = 1
        finally:
            sys.stdin = old_stdin
        return {"rc": rc, "out": out.getvalue(), "err": err.getvalue()}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw = await reader.readline()
            req = json.loads(raw or b"{}")
            self.last_call = time.monotonic()
            if req.get("ping"):
                resp = {
                    "ok": True,
                    "account": self.account,
                    "pid": os.getpid(),
                    "connected": bool(self.client and self.client.is_connected()),
                }
            elif req.get("stop"):
                resp = {"ok": True, "stopping": True}
                self.stop_event.set()
            elif req.get("op") == "dialogs_rich":
                async with self.lock:
                    resp = await asyncio.wait_for(
                        self.dialogs_rich(int(req.get("limit") or 60), bool(req.get("include_archived", False))),
                        timeout=float(req.get("timeout") or 30),
                    )
            else:
                async with self.lock:
                    resp = await asyncio.wait_for(
                        self.execute(req.get("argv") or [], req.get("stdin")),
                        timeout=float(req.get("timeout") or 170),
                    )
        except asyncio.TimeoutError:
            resp = {"rc": 1, "out": "", "err": "Timeout in tgd"}
        except Exception as e:  # noqa: BLE001
            resp = {"fallback": True, "reason": type(e).__name__}
        self.last_call = time.monotonic()
        writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode())
        with contextlib.suppress(Exception):
            await writer.drain()
            writer.close()

    async def idle_watch(self, server):
        while not self.stop_event.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.stop_event.wait(), timeout=60)
            if self.stop_event.is_set() or (time.monotonic() - self.last_call > IDLE_EXIT and not self.lock.locked()):
                break
        server.close()
        if self.client:
            with contextlib.suppress(Exception):
                await self.client.disconnect()

    async def main(self):
        RUN_DIR.mkdir(mode=0o700, exist_ok=True)
        path = sock_path(self.account)
        self._pidlock = open(RUN_DIR / f"tg-{self.account}.lock", "a")
        try:
            fcntl.flock(self._pidlock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        old = os.umask(0o177)
        server = await asyncio.start_unix_server(self.handle, path=str(path), limit=64 * 1024 * 1024)
        os.umask(old)
        with contextlib.suppress(Exception):
            await self.ensure_client()
        async with server:
            await self.idle_watch(server)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def cli() -> int:
    accounts = load_accounts()
    parser = argparse.ArgumentParser(description="Persistent Telethon Unix-socket daemon for one account.")
    parser.add_argument("account", nargs="?", default=accounts[0] if accounts else "main",
                        help=f"Account name (configured via TG_ACCOUNTS: {', '.join(accounts)})")
    args = parser.parse_args()
    if args.account not in accounts:
        sys.exit(f"account must be one of: {', '.join(accounts)}")
    import logging
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(Daemon(args.account).main())
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
