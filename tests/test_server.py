"""Smoke test: the server module imports against the installed MCP SDK and registers the phase-1 tools."""

import asyncio

from gwmp.server import create_server


def test_tools_registered():
    server = create_server()
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {"list_profiles", "search_gmail_messages", "send_gmail_message"} <= names
