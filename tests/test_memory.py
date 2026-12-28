from datetime import UTC, datetime

import pytest

from pi_context import memory
from pi_context.text import pack, truncate

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def order(conn, query):
    return [row["id"] for row in memory.search(conn, query, "facts", now=NOW)]


def test_bm25_ranks_the_better_match_first(conn, add_fact):
    add_fact("misc", "a long note about gardens that mentions swap once among other words")
    best = add_fact("swap", "swap lives in zram swap")
    add_fact("other", "nothing relevant")
    assert order(conn, "swap")[0] == best
    assert len(order(conn, "swap")) == 2


def test_importance_and_recency_break_equal_relevance(conn, add_fact):
    old = add_fact("swap", "use zram", updated="2024-01-01T00:00:00Z")
    new = add_fact("swap", "use zram")
    important = add_fact("swap", "use zram", importance=3)
    assert order(conn, "zram") == [important, new, old]


def test_strong_match_beats_important_weak_match(conn, add_fact):
    for i in range(10):
        add_fact("filler", f"unrelated text number {i}")
    weak = add_fact("misc", "one swap mention inside " + "many other words " * 30, importance=3)
    strong = add_fact("zram swap", "zram swap", importance=1)
    assert order(conn, "zram swap") == [strong, weak]


@pytest.mark.parametrize("max_tokens", [1, 10, 50, 200])
def test_token_cap_is_never_exceeded(conn, add_fact, add_episode, max_tokens):
    for i in range(30):
        add_fact(f"topic {i}", "swap " * 60)
        add_episode(f"topic {i}", "swap " * 60, notes="avoid this " * 10)
    for result in (
        memory.recall_memory(conn, "swap", "all", max_tokens),
        memory.get_startup_brief(conn, None, max_tokens),
    ):
        assert 0 < len(result) <= max_tokens * 4
    assert len(memory.get_recent_episodes(conn, 100)) <= 4000


def test_truncation_is_clean():
    assert truncate("alpha bravo charlie", 14) == "alpha bravo…"
    assert truncate("short", 10) == "short"
    assert pack(["one", "two"], 100) == "one\n\ntwo"


@pytest.mark.parametrize("status", memory.FLAGS)
def test_flagged_rows_are_hidden_everywhere_but_kept(conn, remote, add_fact, add_episode, status):
    fact = add_fact("walrus", "walrus fact", importance=3)
    episode = add_episode("walrus", "walrus episode")
    assert "walrus fact" in memory.recall_memory(remote, "walrus")
    memory.flag_memory(remote, "facts", fact, status)
    memory.flag_memory(remote, "episodes", episode, status)
    for result in (
        memory.recall_memory(remote, "walrus"),
        memory.get_startup_brief(remote),
        memory.get_recent_episodes(remote),
    ):
        assert "walrus" not in result
    for table in ("facts", "episodes"):
        assert conn.execute(f"SELECT status FROM {table}").fetchone()[0] == status


def test_flag_rejects_bad_input(remote, add_fact):
    fact = add_fact("a", "b")
    for args in [("facts", 99, "suppressed"), ("facts", fact, "active"),
                 ("memory_inbox", 1, "suppressed")]:
        with pytest.raises(ValueError):
            memory.flag_memory(remote, *args)


def test_startup_brief_mixes_facts_and_project_episodes(conn, add_fact, add_episode):
    add_fact("rule", "minor", importance=1)
    add_fact("rule", "major", importance=3)
    add_episode("old", "oldest", project="hub", created="2025-01-01T00:00:00Z")
    for day in (1, 2, 3):
        add_episode("s", f"session {day}", project="hub", created=f"2026-01-0{day}T00:00:00Z")
    add_episode("s", "elsewhere", project="garden", created="2026-02-01T00:00:00Z")
    result = memory.get_startup_brief(conn, "Hub")
    assert result.index("major") < result.index("minor") < result.index("session 3")
    assert "session 1" in result
    assert "oldest" not in result and "elsewhere" not in result


def test_anti_loop_notes_survive_a_tight_budget(conn, add_episode):
    add_episode("s", "long summary " * 100, notes="do not retry zswap")
    assert "do not retry zswap" in memory.get_startup_brief(conn, None, 50)


def snapshot(conn, *tables):
    return [tuple(map(tuple, conn.execute(f"SELECT * FROM {t}"))) for t in tables]


def test_propose_writes_only_to_the_inbox(conn, remote, vault, add_fact, add_episode):
    add_fact("a", "b")
    add_episode("c", "d")
    tables = ("facts", "episodes", "vault_sections", "vault_files")
    before = snapshot(conn, *tables)
    files = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in vault.rglob("*")}
    memory.propose_memory(remote, "episode", "zram", "It worked.", 3, "hub", "Not zswap.", "laptop")
    memory.propose_memory(remote, "fact", "zram", "Swap is zram only.")
    assert snapshot(conn, *tables) == before
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in vault.rglob("*")} == files
    rows = memory.pending(conn)
    assert [(r["kind"], r["status"], r["source_device"]) for r in rows] == [
        ("episode", "pending", "laptop"),
        ("fact", "pending", None),
    ]
    assert memory.recall_memory(remote, "zram") == "No matching memories."


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "rule"},
        {"importance": 4},
        {"topic": "  "},
        {"content": ""},
        {"content": "x" * 2001},
        {"project": "hub"},
        {"anti_loop_notes": "x"},
    ],
)
def test_propose_rejects_bad_input(remote, bad):
    with pytest.raises(ValueError):
        memory.propose_memory(remote, **{"kind": "fact", "topic": "t", "content": "c", **bad})


def test_repeat_proposals_and_a_full_inbox(conn, remote, monkeypatch):
    memory.propose_memory(remote, "fact", "t", "c")
    assert "Already pending" in memory.propose_memory(remote, "fact", "t", "c")
    monkeypatch.setattr(memory, "MAX_PENDING", 1)
    with pytest.raises(ValueError, match="full"):
        memory.propose_memory(remote, "fact", "t", "different")
    assert len(memory.pending(conn)) == 1
