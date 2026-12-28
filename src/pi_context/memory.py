"""AI memory: recall, proposals, flags, and local-only promotion.

Tables: facts and episodes are durable; memory_inbox holds unreviewed proposals.
Rows are never deleted. Only status = 'active' rows are ever recalled.
"""

import sqlite3
from datetime import UTC, datetime

from . import db
from .text import fts_query, pack, truncate

SCOPES = {"facts": ("facts",), "episodes": ("episodes",), "all": ("facts", "episodes")}
FLAGS = ("superseded", "suppressed")

MAX_CONTENT = 2000
MAX_LABEL = 120
MAX_PENDING = 500  # stops a looping agent from filling the SD card

_CANDIDATES = 50
_HALF_LIFE_DAYS = 90
_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"

# Column weights follow the order of the FTS columns: a topic hit counts double.
_SEARCH = {
    "facts": """SELECT 'facts' AS source, t.*, t.updated_at AS stamp,
                       -bm25(facts_fts, 2.0, 1.0) AS relevance
                FROM facts_fts JOIN facts t ON t.id = facts_fts.rowid
                WHERE facts_fts MATCH ? AND t.status = 'active'
                ORDER BY relevance DESC, t.id LIMIT ?""",
    "episodes": """SELECT 'episodes' AS source, t.*, t.created_at AS stamp,
                          -bm25(episodes_fts, 1.0, 2.0, 1.0, 1.0) AS relevance
                   FROM episodes_fts JOIN episodes t ON t.id = episodes_fts.rowid
                   WHERE episodes_fts MATCH ? AND t.status = 'active'
                   ORDER BY relevance DESC, t.id LIMIT ?""",
}


def render_fact(row: sqlite3.Row) -> str:
    return f"[fact {row['id']}] {row['topic']}: {row['content']}"


def render_episode(row: sqlite3.Row) -> str:
    """Anti-loop notes come first, so a token cap cuts the summary before them."""
    label = " | ".join(
        part for part in (f"episode {row['id']}", row["project"], row["created_at"][:10]) if part
    )
    lines = [f"[{label}] {row['topic']}"]
    if row["anti_loop_notes"]:
        lines.append(f"Avoid: {row['anti_loop_notes']}")
    lines.append(row["summary"])
    return "\n".join(lines)


_RENDER = {"facts": render_fact, "episodes": render_episode}


def _score(row: sqlite3.Row, best: float, now: datetime) -> float:
    """70% text relevance, 15% recency, 15% importance, each scaled to 0..1."""
    age = now - datetime.fromisoformat(row["stamp"])
    recency = 0.5 ** (max(age.total_seconds(), 0) / 86400 / _HALF_LIFE_DAYS)
    relevance = row["relevance"] / best if best > 0 else 0
    return 0.7 * relevance + 0.15 * recency + 0.15 * (row["importance"] - 1) / 2


def search(
    conn: sqlite3.Connection, query: str, scope: str = "all", now: datetime | None = None
) -> list[sqlite3.Row]:
    """Active memories matching any query word, best first."""
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of: {', '.join(SCOPES)}")
    match = fts_query(query)
    if not match:
        return []
    rows = [
        row
        for table in SCOPES[scope]
        for row in conn.execute(_SEARCH[table], (match, _CANDIDATES))
    ]
    best = max((row["relevance"] for row in rows), default=0)
    now = now or datetime.now(UTC)
    # Ties break on table and id, so equal scores always come back in one order.
    return sorted(rows, key=lambda r: (-_score(r, best, now), r["source"], r["id"]))


def recall_memory(
    conn: sqlite3.Connection, query: str, scope: str = "all", max_tokens: int = 500
) -> str:
    rows = search(conn, query, scope)
    if not rows:
        return "No matching memories."
    return pack((_RENDER[row["source"]](row) for row in rows), max_tokens)


def _recent_episodes(
    conn: sqlite3.Connection, limit: int, project: str | None
) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM episodes
           WHERE status = 'active' AND (:project IS NULL OR project = :project COLLATE NOCASE)
           ORDER BY created_at DESC, id DESC LIMIT :limit""",
        {"project": project, "limit": limit},
    ).fetchall()


def get_recent_episodes(
    conn: sqlite3.Connection, limit: int = 5, project: str | None = None
) -> str:
    rows = _recent_episodes(conn, min(max(limit, 1), 20), project)
    if not rows:
        return "No episodes recorded."
    return pack(map(render_episode, rows), 1000)


def get_startup_brief(
    conn: sqlite3.Connection, project: str | None = None, max_tokens: int = 300
) -> str:
    """Top facts, then up to three recent episodes, each with a share of the budget."""
    facts = conn.execute(
        """SELECT * FROM facts WHERE status = 'active'
           ORDER BY importance DESC, updated_at DESC, id DESC LIMIT 10"""
    ).fetchall()
    episodes = _recent_episodes(conn, 3, project)
    if not facts and not episodes:
        return "No memories recorded yet."
    fact_tokens = max_tokens // 2 if episodes else max_tokens
    parts = [pack(map(render_fact, facts), fact_tokens)] if facts else []
    if episodes:
        used = sum(len(part) for part in parts)
        # Leave two characters per episode for the blank line pack() adds.
        share = (max_tokens * 4 - used) // len(episodes) - 2
        parts += [truncate(render_episode(row), share) for row in episodes]
    return pack(parts, max_tokens)


def _label(name: str, value: str | None) -> str | None:
    """Collapse a short field to one line; blank becomes None."""
    value = " ".join((value or "").split())
    if len(value) > MAX_LABEL:
        raise ValueError(f"{name} is over {MAX_LABEL} characters")
    return value or None


def _body(name: str, value: str | None) -> str | None:
    value = (value or "").strip()
    if len(value) > MAX_CONTENT:
        raise ValueError(f"{name} is over {MAX_CONTENT} characters")
    return value or None


def propose_memory(
    conn: sqlite3.Connection,
    kind: str,
    topic: str,
    content: str,
    importance: int = 2,
    project: str | None = None,
    anti_loop_notes: str | None = None,
    source_device: str | None = None,
) -> str:
    """Queue a candidate for review. The only table this writes is memory_inbox."""
    if kind not in ("fact", "episode"):
        raise ValueError("kind must be 'fact' or 'episode'")
    if importance not in (1, 2, 3):
        raise ValueError("importance must be 1, 2 or 3")
    clean = {
        "kind": kind,
        "project": _label("project", project),
        "topic": _label("topic", topic),
        "content": _body("content", content),
        "anti_loop_notes": _body("anti_loop_notes", anti_loop_notes),
        "importance": importance,
        "source_device": _label("source_device", source_device),
    }
    if not clean["topic"] or not clean["content"]:
        raise ValueError("topic and content are required")
    if kind == "fact" and (clean["project"] or clean["anti_loop_notes"]):
        raise ValueError(
            "facts are global: put project in the topic, or use kind='episode' "
            "for project and anti_loop_notes"
        )

    with db.transaction(conn):
        repeat = conn.execute(
            """SELECT id FROM memory_inbox
               WHERE status = 'pending' AND kind = :kind AND topic = :topic
                 AND content = :content AND project IS :project
                 AND anti_loop_notes IS :anti_loop_notes""",
            clean,
        ).fetchone()
        if repeat:
            return f"Already pending review as inbox item {repeat['id']}."
        pending = conn.execute(
            "SELECT count(*) FROM memory_inbox WHERE status = 'pending'"
        ).fetchone()[0]
        if pending >= MAX_PENDING:
            raise ValueError("the inbox is full: review it with memory_scribe.py first")
        cursor = conn.execute(
            """INSERT INTO memory_inbox
                   (kind, project, topic, content, anti_loop_notes, importance, source_device)
               VALUES (:kind, :project, :topic, :content, :anti_loop_notes,
                       :importance, :source_device)""",
            clean,
        )
    return f"Queued as inbox item {cursor.lastrowid}, pending local review."


def flag_memory(conn: sqlite3.Connection, table: str, memory_id: int, status: str) -> str:
    """Hide a memory from recall. The row and its text are kept."""
    if table not in ("facts", "episodes"):
        raise ValueError("table must be 'facts' or 'episodes'")
    if status not in FLAGS:
        raise ValueError("status must be 'superseded' or 'suppressed'")
    touch = f", updated_at = {_NOW}" if table == "facts" else ""
    cursor = conn.execute(
        f"UPDATE {table} SET status = ?{touch} WHERE id = ?", (status, memory_id)
    )
    if not cursor.rowcount:
        raise ValueError(f"no row {memory_id} in {table}")
    return f"{table} {memory_id} is now {status}."


# Local only: the scribe CLI calls these, and the server's connection refuses them.


def pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM memory_inbox WHERE status = 'pending' ORDER BY id"
    ).fetchall()


def _claim(conn: sqlite3.Connection, inbox_id: int, status: str) -> sqlite3.Row:
    """Move one pending item to its final status, and return it."""
    row = conn.execute("SELECT * FROM memory_inbox WHERE id = ?", (inbox_id,)).fetchone()
    if row is None:
        raise ValueError(f"no inbox item {inbox_id}")
    if row["status"] != "pending":
        raise ValueError(f"inbox item {inbox_id} is already {row['status']}")
    conn.execute("UPDATE memory_inbox SET status = ? WHERE id = ?", (status, inbox_id))
    return row


def promote(conn: sqlite3.Connection, inbox_id: int) -> tuple[str, int]:
    """Copy a pending item into facts or episodes. Returns (table, new id)."""
    with db.transaction(conn):
        row = _claim(conn, inbox_id, "promoted")
        if row["kind"] == "fact":
            table = "facts"
            cursor = conn.execute(
                "INSERT INTO facts(topic, content, importance) VALUES (?, ?, ?)",
                (row["topic"], row["content"], row["importance"]),
            )
        else:
            table = "episodes"
            # Keep the session's own date, not the date it was reviewed.
            cursor = conn.execute(
                """INSERT INTO episodes
                       (project, topic, summary, anti_loop_notes, importance, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    row["project"],
                    row["topic"],
                    row["content"],
                    row["anti_loop_notes"],
                    row["importance"],
                    row["created_at"],
                ),
            )
    return table, cursor.lastrowid


def reject(conn: sqlite3.Connection, inbox_id: int) -> None:
    with db.transaction(conn):
        _claim(conn, inbox_id, "rejected")
