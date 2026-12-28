import asyncio

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from pi_context import memory
from pi_context.indexer import index_vault
from pi_context.server import create_server

TOOLS = {
    "get_active_context", "search_context", "get_recent_logs", "list_decisions",
    "get_startup_brief", "recall_memory", "get_recent_episodes", "propose_memory",
    "flag_memory",
}  # fmt: skip


def session(steps):
    """Run async `steps(client)` against an in-memory server."""

    async def main():
        async with Client(create_server()) as client:
            return await steps(client)

    return asyncio.run(main())


def test_only_the_agreed_tools_are_exposed(conn):
    async def steps(client):
        return {tool.name for tool in await client.list_tools()}

    assert session(steps) == TOOLS


def test_vault_and_memory_tools_work_end_to_end(conn, vault, add_fact):
    index_vault(conn, vault)
    fact = add_fact("swap", "zram only", importance=3)

    async def steps(client):
        async def call(name, **args):
            return (await client.call_tool(name, args)).data

        assert "Add systemd units" in await call("get_active_context", project="hub")
        assert "vector database" in await call("list_decisions", topic="sqlite")
        assert "No open router ports" in await call("search_context", query="router")
        assert isinstance(await call("get_recent_logs"), str)
        assert "zram only" in await call("get_startup_brief")
        await call("propose_memory", kind="fact", topic="ram", content="1 GB")
        assert "zram only" in await call("recall_memory", query="zram")
        await call("flag_memory", table="facts", memory_id=fact, status="superseded")
        assert "zram only" not in await call("recall_memory", query="zram")
        assert "No episodes" in await call("get_recent_episodes")

    session(steps)
    assert [row["topic"] for row in memory.pending(conn)] == ["ram"]


def test_parallel_calls_share_the_connection_safely(conn):
    async def steps(client):
        await asyncio.gather(
            *(
                client.call_tool(
                    "propose_memory", {"kind": "fact", "topic": "t", "content": f"c{i}"}
                )
                for i in range(25)
            )
        )

    session(steps)
    assert len(memory.pending(conn)) == 25


def test_bad_input_is_reported_to_the_client(conn):
    async def steps(client):
        with pytest.raises(ToolError, match="facts are global"):
            await client.call_tool(
                "propose_memory",
                {"kind": "fact", "topic": "t", "content": "c", "project": "hub"},
            )
        with pytest.raises(ToolError):
            await client.call_tool(
                "flag_memory", {"table": "facts", "memory_id": 1, "status": "active"}
            )

    session(steps)
