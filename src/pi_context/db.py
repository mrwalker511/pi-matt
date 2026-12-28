"""SQLite connections, schema migrations and the write guard for the MCP server."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import config

_STATUS = "CHECK (status IN ('active', 'superseded', 'suppressed'))"
_NOW = "DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"


def _synced_fts(table: str, columns: tuple[str, ...]) -> tuple[str, ...]:
    """An FTS5 index over `table`, plus the triggers that keep it in step.

    The index holds no copy of the text (external content). The update trigger
    ignores status-only changes: hidden rows are filtered at query time.
    """
    cols = ", ".join(columns)
    new = ", ".join(f"new.{c}" for c in columns)
    old = ", ".join(f"old.{c}" for c in columns)
    add = f"INSERT INTO {table}_fts(rowid, {cols}) VALUES (new.id, {new});"
    remove = (
        f"INSERT INTO {table}_fts({table}_fts, rowid, {cols}) "
        f"VALUES ('delete', old.id, {old});"
    )
    return (
        f"""CREATE VIRTUAL TABLE IF NOT EXISTS {table}_fts USING fts5(
            {cols}, content='{table}', content_rowid='id', tokenize='porter unicode61')""",
        f"CREATE TRIGGER IF NOT EXISTS {table}_ai AFTER INSERT ON {table} BEGIN {add} END",
        f"CREATE TRIGGER IF NOT EXISTS {table}_ad AFTER DELETE ON {table} BEGIN {remove} END",
        f"""CREATE TRIGGER IF NOT EXISTS {table}_au AFTER UPDATE OF {cols} ON {table}
            BEGIN {remove} {add} END""",
    )


# One entry per schema version. Only ever append; never edit a released entry.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    # 1: the vault index. Disposable, rebuilt from Markdown at any time.
    (
        """CREATE TABLE IF NOT EXISTS vault_files (
            path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS vault_sections (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL,
            project TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            heading TEXT NOT NULL,
            body TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS vault_sections_path ON vault_sections(path, ordinal)",
        *_synced_fts("vault_sections", ("path", "heading", "body")),
    ),
    # 2: AI memory. Durable, and not rebuildable: back this up.
    (
        f"""CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            content TEXT NOT NULL,
            importance INTEGER NOT NULL DEFAULT 2 CHECK (importance BETWEEN 1 AND 3),
            status TEXT NOT NULL DEFAULT 'active' {_STATUS},
            created_at TEXT NOT NULL {_NOW},
            updated_at TEXT NOT NULL {_NOW})""",
        f"""CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT,
            topic TEXT NOT NULL,
            summary TEXT NOT NULL,
            anti_loop_notes TEXT,
            importance INTEGER NOT NULL DEFAULT 2 CHECK (importance BETWEEN 1 AND 3),
            status TEXT NOT NULL DEFAULT 'active' {_STATUS},
            created_at TEXT NOT NULL {_NOW})""",
        f"""CREATE TABLE IF NOT EXISTS memory_inbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('fact', 'episode')),
            project TEXT,
            topic TEXT NOT NULL,
            content TEXT NOT NULL,
            anti_loop_notes TEXT,
            importance INTEGER NOT NULL DEFAULT 2 CHECK (importance BETWEEN 1 AND 3),
            source_device TEXT,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'promoted', 'rejected')),
            created_at TEXT NOT NULL {_NOW})""",
        "CREATE INDEX IF NOT EXISTS memory_inbox_status ON memory_inbox(status, id)",
        *_synced_fts("facts", ("topic", "content")),
        *_synced_fts("episodes", ("project", "topic", "summary", "anti_loop_notes")),
    ),
)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Take the write lock up front, then commit, or roll back on any error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> None:
    """Bring the schema up to date. Writes nothing when it already is."""
    if _version(conn) >= len(MIGRATIONS):
        return
    with transaction(conn):
        # Read again under the lock: another process may have just migrated.
        for number in range(_version(conn), len(MIGRATIONS)):
            for statement in MIGRATIONS[number]:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number + 1}")


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the database with full local rights (indexer and scribe)."""
    path = config.require_outside_vault(path or config.db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit mode: transactions are explicit, through transaction().
    # The server shares one connection between threads, behind a lock.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")  # fewer SD card flushes; safe with WAL
    migrate(conn)
    return conn


_READS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
    sqlite3.SQLITE_TRANSACTION,
}
_FLAG_COLUMNS = {("facts", "status"), ("facts", "updated_at"), ("episodes", "status")}


def _remote_policy(action, arg1, arg2, _database, _trigger) -> int:
    if action in _READS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_INSERT and arg1 == "memory_inbox":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_UPDATE and (arg1, arg2) in _FLAG_COLUMNS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg1 == "data_version":  # FTS5 reads this
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect_remote(path: Path | None = None) -> sqlite3.Connection:
    """Open the database for the MCP server.

    SQLite itself then refuses every write except adding to memory_inbox and
    changing the status of a fact or episode, whatever the tool code does.
    """
    conn = connect(path)
    conn.set_authorizer(_remote_policy)
    return conn
