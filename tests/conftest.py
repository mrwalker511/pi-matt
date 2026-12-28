import pytest

from pi_context import db

STATUS = """---
owner: test
---
# Status

## Hub
Indexer is running.

## Garden
Tomatoes planted.
"""
BACKLOG = """# Backlog
## Hub
- [x] Flash SD card
- [ ] Add systemd units
- [ ] Test from laptop
"""
LOG = """# Log
## 2026-01-10
Installed Tailscale.
## 2026-01-09
Flashed the card.
## 2025-12-01
Ancient history.
"""
DECISIONS = """# Decisions
## Use SQLite FTS5
No vector database on the Pi.
## Use Tailscale
No open router ports.
"""


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "PiVault"
    root.mkdir()
    files = {
        "Status.md": STATUS,
        "Backlog.md": BACKLOG,
        "Log.md": LOG,
        "Decisions.md": DECISIONS,
        "Brief.md": "# Brief\nA context hub.\n",
    }
    for name, text in files.items():
        (root / name).write_text(text)
    monkeypatch.setenv("PI_CONTEXT_VAULT", str(root))
    monkeypatch.setenv("PI_CONTEXT_DB", str(tmp_path / "context.db"))
    return root


@pytest.fixture
def conn(vault):
    connection = db.connect()
    yield connection
    connection.close()


@pytest.fixture
def remote(conn):
    connection = db.connect_remote()
    yield connection
    connection.close()


@pytest.fixture
def add_fact(conn):
    def add(topic, content, importance=2, status="active", updated="2026-01-01T00:00:00Z"):
        return conn.execute(
            """INSERT INTO facts(topic, content, importance, status, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (topic, content, importance, status, updated),
        ).lastrowid

    return add


@pytest.fixture
def add_episode(conn):
    def add(topic, summary, project=None, notes=None, status="active",
            created="2026-01-01T00:00:00Z"):
        return conn.execute(
            """INSERT INTO episodes(project, topic, summary, anti_loop_notes, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (project, topic, summary, notes, status, created),
        ).lastrowid

    return add
