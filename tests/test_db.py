import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from pi_context import db


@pytest.mark.parametrize("opener", [db.connect, db.connect_remote])
def test_every_connection_uses_wal_and_busy_timeout(vault, opener):
    if opener is db.connect_remote:
        # The guard blocks PRAGMAs, so read these before it is switched on.
        conn = opener()
        conn.set_authorizer(None)
    else:
        conn = opener()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.close()


def test_migration_is_idempotent_and_keeps_data(conn, add_fact):
    add_fact("hardware", "Pi 3B")
    schema = conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
    db.migrate(conn)
    conn.execute("PRAGMA user_version = 0")  # force every statement to run again
    db.migrate(conn)
    assert conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall() == schema
    assert conn.execute("SELECT count(*) FROM facts").fetchone()[0] == 1


def test_first_start_race(vault):
    with ThreadPoolExecutor(8) as pool:
        for conn in pool.map(lambda _: db.connect(), range(8)):
            assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
            conn.close()


def hits(conn, table, word):
    query = f"SELECT rowid FROM {table}_fts WHERE {table}_fts MATCH ?"
    return [row[0] for row in conn.execute(query, (word,))]


@pytest.mark.parametrize(("table", "column"), [("facts", "content"), ("episodes", "summary")])
def test_fts_triggers_follow_insert_update_delete(conn, table, column):
    row_id = conn.execute(
        f"INSERT INTO {table}(topic, {column}) VALUES ('t', 'alpha')"
    ).lastrowid
    assert hits(conn, table, "alpha") == [row_id]
    conn.execute(f"UPDATE {table} SET {column} = 'bravo'")
    assert hits(conn, table, "alpha") == []
    assert hits(conn, table, "bravo") == [row_id]
    conn.execute(f"UPDATE {table} SET status = 'suppressed'")
    conn.execute(f"DELETE FROM {table}")
    assert hits(conn, table, "bravo") == []
    conn.execute(f"INSERT INTO {table}_fts({table}_fts, rank) VALUES ('integrity-check', 1)")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO facts(topic, content) VALUES ('x', 'y')",
        "INSERT INTO episodes(topic, summary) VALUES ('x', 'y')",
        "UPDATE facts SET content = 'y'",
        "UPDATE episodes SET summary = 'y'",
        "UPDATE memory_inbox SET status = 'promoted'",
        "DELETE FROM facts",
        "DELETE FROM memory_inbox",
        "DELETE FROM vault_sections",
        "INSERT INTO facts_fts(facts_fts) VALUES ('delete-all')",
        "DROP TABLE facts",
        "CREATE TABLE x(y)",
        "ATTACH DATABASE ':memory:' AS other",
        "PRAGMA user_version = 0",
    ],
)
def test_server_connection_refuses_other_writes(remote, sql):
    with pytest.raises(sqlite3.DatabaseError, match="not authorized|prohibited"):
        remote.execute(sql)


def test_database_cannot_live_in_the_vault(vault):
    with pytest.raises(ValueError, match="read-only vault"):
        db.connect(vault / "context.db")
