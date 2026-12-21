#!/usr/bin/env python3
"""Client for tgd.py: run a tg.py command through the persistent Unix-socket daemon.

    import tgfast
    res = tgfast.call(private_dir_or_account, argv, stdin=None, timeout=180)
    # -> (returncode, stdout, stderr) or None (caller falls back to tg.py)

If the daemon is not running it is started in the background; subsequent calls
execute in ~0.1-0.3s. Pure Python stdlib (3.9+).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN_DIR = Path(os.environ.get("TGD_RUN_DIR", str(HERE / ".run"))).expanduser()
TG_ROOT = Path(os.environ.get("TG_ROOT", str(Path.home() / "telegram-user-mcp"))).expanduser()
TG_PYTHON = Path(os.environ.get("TG_PYTHON", str(TG_ROOT / "venv" / "bin" / "python"))).expanduser()


def configured_accounts() -> tuple[str, ...]:
    raw = os.environ.get("TG_ACCOUNTS", "personal,work,main")
    return tuple(a.strip() for a in raw.split(",") if a.strip())


def account_of(private_or_account: str) -> str | None:
    accounts = configured_accounts()
    s = str(private_or_account).rstrip("/")
    if s in accounts:
        return s
    p = Path(s)
    if p.name == "private" and p.parent.name in accounts:
        return p.parent.name
    return None


def _spawn(account: str) -> None:
    RUN_DIR.mkdir(mode=0o700, exist_ok=True)
    log = open(RUN_DIR / f"tg-{account}.log", "ab")
    subprocess.Popen(
        [str(TG_PYTHON), str(HERE / "tgd.py"), account],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
        close_fds=True,
    )


def _request(account: str, payload: dict, timeout: float) -> dict | None:
    path = RUN_DIR / f"tg-{account}.sock"
    if not path.exists():
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
    except OSError:
        s.close()
        return None
    try:
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf or b"{}")
    except (OSError, ValueError):
        # The request reached the daemon but the answer was lost: never retry via tg.py,
        # a send may already have happened.
        return {"rc": 1, "out": "", "err": "tgd: no answer (request may have run; check chat before retrying)"}
    finally:
        s.close()


def ping(account: str) -> dict | None:
    resp = _request(account, {"ping": True}, 2)
    return resp if resp and resp.get("ok") else None


def stop(account: str) -> bool:
    resp = _request(account, {"stop": True}, 2)
    return bool(resp and resp.get("ok"))


def ensure(account: str, wait: float = 0.0) -> bool:
    """True if the daemon answers; starts it otherwise (optionally waiting up to `wait` s)."""
    if ping(account):
        return True
    if os.environ.get("TGFAST_DISABLE"):
        return False
    _spawn(account)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if ping(account):
            return True
    return False


def dialogs_rich(
    account: str,
    limit: int = 60,
    include_archived: bool = False,
    timeout: float = 25,
    wait_start: float = 8.0,
) -> dict | None:
    if os.environ.get("TGFAST_DISABLE"):
        return None
    acc = account_of(account)
    if not acc:
        return None
    payload = {"op": "dialogs_rich", "limit": limit, "include_archived": include_archived, "timeout": timeout}
    resp = _request(acc, payload, timeout + 2)
    if resp is None:
        if not ensure(acc, wait_start):
            return None
        resp = _request(acc, payload, timeout + 2)
    if not resp or not resp.get("ok"):
        return None
    return resp


def call(
    private_or_account: str,
    argv: list[str],
    stdin: str | None = None,
    timeout: float = 180,
    wait_start: float = 0.0,
):
    if os.environ.get("TGFAST_DISABLE"):
        return None
    account = account_of(private_or_account)
    if not account:
        return None
    resp = _request(account, {"argv": list(argv), "stdin": stdin, "timeout": max(5, timeout - 5)}, timeout)
    if resp is None:
        if not ensure(account, wait_start):
            return None
        resp = _request(account, {"argv": list(argv), "stdin": stdin, "timeout": max(5, timeout - 5)}, timeout)
    if not resp or resp.get("fallback") or "rc" not in resp:
        return None
    return int(resp["rc"]), resp.get("out") or "", resp.get("err") or ""


def run_tg(account: str, argv: list[str], stdin: str | None = None, timeout: float = 180) -> tuple[int, str, str]:
    """Fast path with automatic fallback to the tg.py subprocess."""
    res = call(account, argv, stdin, timeout, wait_start=8)
    if res is not None:
        return res
    env = dict(
        os.environ,
        TG_PRIVATE_DIR=str(TG_ROOT / "accounts" / account / "private"),
        TG_OUTBOX=os.environ.get("TG_OUTBOX", str(TG_ROOT / "outbox")),
    )
    p = subprocess.run(
        [str(TG_PYTHON), str(TG_ROOT / "client" / "tg.py"), *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        input=stdin,
    )
    return p.returncode, p.stdout, p.stderr


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        accs = "|".join(configured_accounts())
        print(f"usage: tgfast.py <{accs}> <tg.py command> [args...]")
        sys.exit(0)
    if len(sys.argv) < 3:
        accs = "|".join(configured_accounts())
        sys.exit(f"usage: tgfast.py <{accs}> <tg.py command> [args...]")
    rc, out, err = run_tg(sys.argv[1], sys.argv[2:])
    sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    sys.exit(rc)
