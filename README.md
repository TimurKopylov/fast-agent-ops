# fast-agent-ops

Low-latency infrastructure primitives for personal and marketing-ops AI agents: a persistent Telethon Unix-socket daemon (`0.1-0.3s` vs `~2s` cold start) paired with compact Notion and Calendar CLI helpers.

## Problem

AI agents executing frequent Telegram, Notion, and calendar operations hit two practical walls:

1. **Cold-start overhead**: spawning Python, importing Telethon, and completing a fresh MTProto handshake on every tool call adds ~2 seconds of latency and risks SQLite session-lock contention.
2. **Schema bloat**: raw MCP tool calls burn context tokens and fail when agents guess database IDs, property names, or timezone offsets.

## How It Works

`fast-agent-ops` separates transport speed from agent reasoning:

- **Persistent Telegram Socket Daemon (`tgd.py`, `tgfast.py`)**: clones the Telethon auth key and entity cache into an in-memory `MemorySession` under a short `fcntl.flock` read, then serves commands over a `0600` Unix domain socket inside a `0700` runtime directory with an automatic idle timeout.
- **Idempotency Guard for Mutating Commands**: commands that send, edit, draft, click, or unschedule messages (`MUTATING`) never auto-retry through cold fallback if a socket read times out, preventing duplicate outreach.
- **Privacy Blocklist**: optional `TGD_BLOCKED_CHAT_IDS` excludes sensitive chats from `dialogs_rich` summaries at the transport layer.
- **Compact Notion and Calendar Adapter (`fast_notion.py`)**: wraps Notion MCP queries, page updates, and multi-calendar event aggregation into concise Python helpers with explicit timezone normalization.

## Quick Start

```bash
git clone https://github.com/TimurKopylov/fast-agent-ops.git
cd fast-agent-ops
cp .env.example .env
cp projects.example.json projects.local.json
```

Configure `TG_ROOT`, `TG_ACCOUNTS`, `NOTION_TASKS_DS_ID`, `NOTION_OPEN_VIEW`, and `FAST_PROJECTS_CONFIG` in `.env`, then run:

```bash
python3 cli.py tg personal dialogs --limit 10
python3 cli.py ping personal
python3 cli.py tasks
python3 cli.py cal --days 2
```

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

## Structure

- `tgd.py` — asyncio Unix-socket server holding one `MemorySession` Telethon client per account with idle-exit watchdog and chat privacy blocklist.
- `tgfast.py` — zero-dependency stdlib socket client with automatic daemon bootstrap and graceful fallback signaling.
- `fast_notion.py` — Notion task query/mutation and calendar aggregator via MCP gateway CLI.
- `cli.py` — unified CLI entrypoint (`tg`, `ping`, `stop`, `tasks`, `cal`).
- `tests/test_fast_ops.py` — unit tests covering ID parsing, slot calculation, account resolution, and privacy blocklist parsing.

## License

MIT — Timur Kopylov.
