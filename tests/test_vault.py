from datetime import date

import pytest

from pi_context import vault as tools
from pi_context.indexer import index_vault, split_sections


@pytest.fixture
def indexed(conn, vault):
    index_vault(conn, vault)
    return conn


def test_split_sections_handles_frontmatter_nesting_and_code():
    text = "---\na: 1\n---\nintro\n# One\n```sh\n# not a heading\n```\n## Two\nbody\n# Three\n"
    assert split_sections(text) == [
        ("Frontmatter", "a: 1"),
        ("", "intro"),
        ("One", "```sh\n# not a heading\n```"),
        ("One > Two", "body"),
        ("Three", ""),
    ]


def test_index_picks_up_changes_and_deletions(conn, vault):
    assert index_vault(conn, vault) == (5, 0)
    assert index_vault(conn, vault) == (0, 0)
    (vault / "Status.md").write_text("# Status\nNow using zebra mode.\n")
    (vault / "Brief.md").unlink()
    assert index_vault(conn, vault) == (1, 1)
    assert "zebra" in tools.search_context(conn, "zebra")
    assert tools.search_context(conn, "Tomatoes") == "No matches."


def test_index_skips_hidden_folders_and_outside_symlinks(conn, vault, tmp_path):
    (vault / ".stversions").mkdir()
    (vault / ".stversions" / "Old.md").write_text("walrus")
    (tmp_path / "secret.md").write_text("walrus")
    (vault / "link.md").symlink_to(tmp_path / "secret.md")
    index_vault(conn, vault)
    assert tools.search_context(conn, "walrus") == "No matches."


def test_missing_vault_keeps_the_index(indexed, tmp_path):
    with pytest.raises(FileNotFoundError):
        index_vault(indexed, tmp_path / "gone")
    assert "Tailscale" in tools.search_context(indexed, "tailscale")


def test_active_context_from_shared_files(indexed):
    result = tools.get_active_context(indexed, "hub")
    assert "Indexer is running" in result
    assert "- Add systemd units" in result
    assert "Tomatoes" not in result
    assert "Flash SD card" not in result


def test_active_context_prefers_project_folder(conn, vault):
    (vault / "Garden").mkdir()
    (vault / "Garden" / "Status.md").write_text("# Status\nPruning roses.\n")
    index_vault(conn, vault)
    result = tools.get_active_context(conn, "garden")
    assert "Pruning roses" in result
    assert "Tomatoes" not in result


def test_long_status_does_not_hide_backlog(conn, vault):
    (vault / "Status.md").write_text("# Status\n" + "word " * 5000)
    index_vault(conn, vault)
    result = tools.get_active_context(conn, "hub", max_tokens=100)
    assert "Add systemd units" in result
    assert len(result) <= 400


def test_recent_logs(indexed, conn, vault):
    result = tools.get_recent_logs(indexed, 3, today=date(2026, 1, 11))
    assert result.index("Installed Tailscale") < result.index("Flashed the card")
    assert "Ancient" not in result
    (vault / "Log.md").write_text("# Log\n- 2026-01-10: did a thing\n  more\n- 2025-01-01: old\n")
    index_vault(conn, vault)
    result = tools.get_recent_logs(conn, 3, today=date(2026, 1, 11))
    assert "did a thing" in result and "more" in result and "old" not in result


def test_decisions_come_only_from_decisions_file(indexed):
    result = tools.list_decisions(indexed, "tailscale")
    assert "No open router ports" in result
    assert "Installed Tailscale" not in result


@pytest.mark.parametrize("query", ['"', "a AND", "foo* OR (", "path:x", "--", "", "NEAR("])
def test_search_survives_any_input(indexed, query):
    tools.search_context(indexed, query)
    tools.list_decisions(indexed, query)
