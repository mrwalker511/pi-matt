"""Read-only vault queries. These read the index, never the vault itself."""

import re
import sqlite3
from datetime import date, timedelta

from .text import fts_query, pack

_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_DATED_LINE = re.compile(r"^\s*(?:[-*+]\s+)?[*_\[]*(\d{4}-\d{2}-\d{2})\b")
_OPEN_TASK = re.compile(r"^\s*[-*+]\s+\[ \]\s+(.+)")
_ANY_TASK = re.compile(r"^\s*[-*+]\s+\[.\]\s")
_BULLET = re.compile(r"^\s*[-*+]\s+(.+)")


def _file_sections(
    conn: sqlite3.Connection, filename: str, project: str | None = None
) -> list[sqlite3.Row]:
    """Sections of every file called `filename`, optionally in one project folder."""
    return conn.execute(
        """SELECT path, project, heading, body FROM vault_sections
           WHERE (path = :name COLLATE NOCASE OR path LIKE '%/' || :name)
             AND (:project IS NULL OR project = :project COLLATE NOCASE)
             AND heading != 'Frontmatter'
           ORDER BY path, ordinal""",
        {"name": filename, "project": project},
    ).fetchall()


def _project_sections(
    conn: sqlite3.Connection, filename: str, project: str
) -> list[sqlite3.Row]:
    """The project's own file if it has one, else the shared root file.

    In the shared file, headings naming the project narrow it to those parts.
    """
    if own := _file_sections(conn, filename, project):
        return own
    shared = _file_sections(conn, filename, "")
    named = [row for row in shared if project.lower() in row["heading"].lower()]
    return named or shared


def _render(row: sqlite3.Row) -> str:
    title = " > ".join(part for part in (row["path"], row["heading"]) if part)
    return f"[{title}]\n{row['body']}".rstrip()


def _open_items(rows: list[sqlite3.Row]) -> list[str]:
    """Unticked tasks, or plain bullets when the backlog uses no checkboxes."""
    lines = [line for row in rows for line in row["body"].splitlines()]
    pattern = _OPEN_TASK if any(map(_ANY_TASK.match, lines)) else _BULLET
    return [match[1].strip() for line in lines if (match := pattern.match(line))]


def get_active_context(
    conn: sqlite3.Connection, project: str, max_tokens: int = 800, max_items: int = 10
) -> str:
    status = [
        _render(row)
        for row in _project_sections(conn, "Status.md", project.strip())
        if row["body"]
    ]
    items = _open_items(_project_sections(conn, "Backlog.md", project.strip()))
    if not status and not items:
        return "No Status.md or Backlog.md content is indexed."
    # Reserve up to half the budget for the backlog, so a long status can't hide it.
    backlog = ""
    if items:
        bullets = "\n".join(f"- {item}" for item in items[:max_items])
        backlog = pack([f"Open backlog items:\n{bullets}"], max_tokens // 2)
    status_tokens = max_tokens - len(backlog) // 4 - 2
    return pack([part for part in (pack(status, status_tokens), backlog) if part], max_tokens)


def search_context(conn: sqlite3.Connection, query: str, max_tokens: int = 800) -> str:
    match = fts_query(query)
    rows = match and conn.execute(
        """SELECT s.path, s.heading,
                  snippet(vault_sections_fts, 2, '', '', '…', 60) AS body
           FROM vault_sections_fts JOIN vault_sections s ON s.id = vault_sections_fts.rowid
           WHERE vault_sections_fts MATCH ?
           ORDER BY bm25(vault_sections_fts, 1.0, 4.0, 1.0), s.id LIMIT 20""",
        (match,),
    ).fetchall()
    if not rows:
        return "No matches."
    return pack(map(_render, rows), max_tokens)


def _log_entries(rows: list[sqlite3.Row]) -> list[tuple[str, str]]:
    """(date, text) pairs, dated by heading or by lines that start with a date."""
    entries: list[tuple[str, str]] = []
    for row in rows:
        if dates := _DATE.findall(row["heading"]):
            if row["body"]:
                entries.append((dates[-1], _render(row)))
            continue
        current: tuple[str, list[str]] | None = None
        for line in row["body"].splitlines():
            if found := _DATED_LINE.match(line):
                if current:
                    entries.append((current[0], "\n".join(current[1]).rstrip()))
                current = (found[1], [line])
            elif current:
                current[1].append(line)
        if current:
            entries.append((current[0], "\n".join(current[1]).rstrip()))
    return entries


def get_recent_logs(
    conn: sqlite3.Connection,
    days: int = 3,
    max_tokens: int = 800,
    today: date | None = None,
) -> str:
    days = min(max(days, 1), 365)
    since = ((today or date.today()) - timedelta(days=days)).isoformat()
    entries = [e for e in _log_entries(_file_sections(conn, "Log.md")) if e[0] >= since]
    if not entries:
        return f"No log entries since {since}."
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return pack((text for _, text in entries), max_tokens)


def list_decisions(conn: sqlite3.Connection, topic: str, max_tokens: int = 800) -> str:
    match = fts_query(topic)
    rows = match and conn.execute(
        """SELECT s.path, s.heading, s.body
           FROM vault_sections_fts JOIN vault_sections s ON s.id = vault_sections_fts.rowid
           WHERE vault_sections_fts MATCH ?
             AND (s.path = 'Decisions.md' COLLATE NOCASE OR s.path LIKE '%/Decisions.md')
           ORDER BY bm25(vault_sections_fts, 0.0, 4.0, 1.0), s.id LIMIT 20""",
        (f"{{heading body}}: ({match})",),
    ).fetchall()
    if not rows:
        return "No matching decisions."
    return pack(map(_render, rows), max_tokens)
