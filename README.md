# pi-context

A small context hub for a Raspberry Pi 3 (1 GB RAM). It serves a Markdown vault and a reviewed AI memory to your other machines over MCP, the protocol AI tools use to call outside services. It runs no models and uses no embeddings, only SQLite with its built-in full-text search (FTS5).

## How it fits together

- **Indexer:** reads the vault into `context.db`. It only opens vault files for reading, and writes nothing when nothing changed.
- **Server:** answers MCP calls from `context.db`. It never opens the vault.
- **Scribe:** a command you run on the Pi to approve or reject proposed memories.

## Set up

```bash
uv sync --no-dev
uv run --no-dev pi-context-index
uv run --no-dev pi-context-server
```

The MCP address is `http://127.0.0.1:8000/mcp`.

| Setting | Default | Meaning |
|---|---|---|
| `PI_CONTEXT_VAULT` | `~/PiVault` | Vault folder |
| `PI_CONTEXT_DB` | `~/.local/share/pi-context/context.db` | Database, must be outside the vault |
| `PI_CONTEXT_HOST` | `127.0.0.1` | Address to listen on |
| `PI_CONTEXT_PORT` | `8000` | Port |
| `PI_CONTEXT_ALLOWED_HOSTS` | `pi-context` | Comma-separated names clients may use to reach the server |

There is no login. Anyone who can reach the port can use every tool, so keep it behind Tailscale and a firewall.

## Vault layout

A project can have its own folder (`PiVault/hub/Status.md`) or a heading in the shared files (`## Hub` in `PiVault/Status.md`). Open backlog items are unticked tasks (`- [ ]`), or plain bullets if the backlog has no checkboxes. Log entries need a `YYYY-MM-DD` date in the heading or at the start of the line.

## Tools

| Tool | Returns or does |
|---|---|
| `get_active_context(project)` | Status plus open backlog items |
| `search_context(query, max_tokens)` | Vault search |
| `get_recent_logs(days)` | Recent log entries |
| `list_decisions(topic)` | Matching decisions |
| `get_startup_brief(project, max_tokens)` | Top facts and the last three sessions |
| `recall_memory(query, scope, max_tokens)` | Memory search |
| `get_recent_episodes(limit, project)` | Session summaries and what to avoid |
| `propose_memory(...)` | Adds a candidate to the inbox |
| `flag_memory(table, memory_id, status)` | Hides a memory as `superseded` or `suppressed` |

Results are capped at about 4 characters per token. Memory search scores 70% text match, 15% recency and 15% importance.

## Memory rules

Clients can only propose. You review on the Pi:

```bash
uv run --no-dev scripts/memory_scribe.py list-inbox
uv run --no-dev scripts/memory_scribe.py promote 12
uv run --no-dev scripts/memory_scribe.py reject 13
uv run --no-dev scripts/memory_scribe.py export-md ~/Memory_Export.md
```

- The server's database connection is locked by SQLite itself. It can add to `memory_inbox` and change the `status` of a fact or episode, and every other write is refused.
- Nothing is deleted. Hidden rows stay in the database.
- Facts are global. Project and anti-loop notes belong to episodes.

**Back up `context.db`.** The vault index can be rebuilt, but the memories exist nowhere else. This needs `sudo apt install sqlite3`:

```bash
sqlite3 ~/.local/share/pi-context/context.db ".backup $HOME/context-backup.db"
```

## Tests

```bash
uv run pytest
```
