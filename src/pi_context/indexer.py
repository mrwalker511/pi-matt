"""Read the Markdown vault into SQLite. Only ever opens vault files for reading."""

import re
import sqlite3
import sys
from pathlib import Path

from . import config, db

_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def split_sections(text: str) -> list[tuple[str, str]]:
    """Split Markdown into (heading path, body) pairs, e.g. ("Hub > Status", ...).

    Frontmatter becomes its own section. Headings in code blocks are ignored.
    """
    lines = text.removeprefix("\ufeff").splitlines()
    sections: list[tuple[str, str]] = []
    if lines and lines[0].strip() == "---":
        end = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == "---"), None)
        if end:
            sections.append(("Frontmatter", "\n".join(lines[1:end]).strip()))
            lines = lines[end + 1 :]

    trail: list[tuple[int, str]] = []
    body: list[str] = []
    fence = ""

    def flush() -> None:
        content = "\n".join(body).strip()
        if trail or content:
            sections.append((" > ".join(title for _, title in trail), content))
        body.clear()

    for line in lines:
        if mark := _FENCE.match(line):
            if not fence:
                fence = mark[1]
            elif mark[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        heading = None if fence else _HEADING.match(line)
        if not heading:
            body.append(line)
            continue
        flush()
        level = len(heading[1])
        trail = [entry for entry in trail if entry[0] < level]
        trail.append((level, heading[2]))
    flush()
    return sections


def _vault_files(vault: Path) -> dict[str, Path]:
    """Markdown files by relative path, skipping hidden folders and symlinks."""
    found = {}
    for path in sorted(vault.rglob("*.md")):
        relative = path.relative_to(vault)
        hidden = any(part.startswith(".") for part in relative.parts)
        if not hidden and path.is_file() and path.resolve().is_relative_to(vault):
            found[relative.as_posix()] = path
    return found


def index_vault(conn: sqlite3.Connection, vault: Path) -> tuple[int, int]:
    """Index new and changed files, and drop deleted ones. Returns both counts."""
    vault = vault.resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"vault not found: {vault}")

    known = {
        row["path"]: (row["mtime_ns"], row["size"])
        for row in conn.execute("SELECT path, mtime_ns, size FROM vault_files")
    }
    found = _vault_files(vault)
    changed = []
    for name, path in found.items():
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if known.get(name) != stamp:
            text = path.read_text(encoding="utf-8", errors="replace")
            changed.append((name, stamp, split_sections(text)))
    removed = known.keys() - found.keys()
    if not changed and not removed:
        return 0, 0  # nothing to do, so no SD card write

    with db.transaction(conn):
        for name in [*removed, *(entry[0] for entry in changed)]:
            conn.execute("DELETE FROM vault_sections WHERE path = ?", (name,))
            conn.execute("DELETE FROM vault_files WHERE path = ?", (name,))
        for name, stamp, sections in changed:
            project = name.split("/")[0] if "/" in name else ""
            conn.execute("INSERT INTO vault_files VALUES (?, ?, ?)", (name, *stamp))
            conn.executemany(
                """INSERT INTO vault_sections(path, project, ordinal, heading, body)
                   VALUES (?, ?, ?, ?, ?)""",
                [(name, project, i, h, b) for i, (h, b) in enumerate(sections)],
            )
    return len(changed), len(removed)


def main() -> None:
    conn = db.connect()
    try:
        changed, removed = index_vault(conn, config.vault_dir())
    except FileNotFoundError as error:
        sys.exit(str(error))
    finally:
        conn.close()
    if changed or removed:
        print(f"indexed {changed} changed, dropped {removed} deleted")


if __name__ == "__main__":
    main()
