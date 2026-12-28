import importlib.util
from pathlib import Path

import pytest

from pi_context import memory

SCRIPT = Path(__file__).parents[1] / "scripts" / "memory_scribe.py"


@pytest.fixture
def scribe():
    spec = importlib.util.spec_from_file_location("memory_scribe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return lambda *args: module.main([str(arg) for arg in args])


def test_list_shows_pending_with_similar_memories(conn, scribe, add_fact, capsys):
    scribe("list-inbox")
    assert "Inbox is empty" in capsys.readouterr().out
    fact = add_fact("swap", "Swap uses zram")
    memory.propose_memory(conn, "fact", "swap", "zram only")
    scribe("list-inbox")
    out = capsys.readouterr().out
    assert "zram only" in out
    assert f"similar facts {fact}: swap: Swap uses zram" in out


def test_promote_moves_each_kind_once(conn, scribe):
    memory.propose_memory(conn, "fact", "swap", "zram only", 3)
    memory.propose_memory(conn, "episode", "setup", "Done.", 2, "hub", "Not zswap.")
    conn.execute("UPDATE memory_inbox SET created_at = '2025-05-05T00:00:00Z'")
    scribe("promote", 1)
    scribe("promote", 2)
    assert "zram only" in memory.recall_memory(conn, "zram")
    episode = conn.execute("SELECT * FROM episodes").fetchone()
    assert (episode["project"], episode["anti_loop_notes"]) == ("hub", "Not zswap.")
    assert episode["created_at"].startswith("2025-05-05")
    with pytest.raises(SystemExit, match="already promoted"):
        scribe("promote", 1)
    assert conn.execute("SELECT count(*) FROM facts").fetchone()[0] == 1


def test_reject_keeps_the_row(conn, scribe):
    memory.propose_memory(conn, "fact", "swap", "wrong")
    scribe("reject", 1)
    assert conn.execute("SELECT status FROM memory_inbox").fetchone()[0] == "rejected"
    assert conn.execute("SELECT count(*) FROM facts").fetchone()[0] == 0
    with pytest.raises(SystemExit, match="no inbox item"):
        scribe("reject", 9)


def test_failed_promotion_leaves_the_item_pending(conn):
    memory.propose_memory(conn, "fact", "swap", "zram")
    conn.execute("CREATE TRIGGER fail BEFORE INSERT ON facts BEGIN SELECT RAISE(ABORT, 'no'); END")
    with pytest.raises(Exception, match="no"):
        memory.promote(conn, 1)
    assert len(memory.pending(conn)) == 1


def test_export_is_read_only_repeatable_and_active_only(scribe, add_fact, tmp_path):
    add_fact("Swap", "zram\n# not a heading")
    add_fact("Swap", "hidden", status="suppressed")
    output = tmp_path / "Memory_Export.md"
    scribe("export-md", output)
    scribe("export-md", output)
    text = output.read_text()
    assert "- zram # not a heading (id 1" in text
    assert "hidden" not in text
    assert output.stat().st_mode & 0o777 == 0o444


def test_export_refuses_vault_and_unrelated_files(scribe, vault, tmp_path, conn):
    before = (vault / "Brief.md").read_bytes()
    for target in (vault / "Brief.md", vault / "Memory_Export.md"):
        with pytest.raises(SystemExit, match="read-only vault"):
            scribe("export-md", target)
    assert (vault / "Brief.md").read_bytes() == before
    assert not (vault / "Memory_Export.md").exists()
    notes = tmp_path / "notes.md"
    notes.write_text("mine")
    with pytest.raises(SystemExit, match="not overwriting"):
        scribe("export-md", notes)
    assert notes.read_text() == "mine"
