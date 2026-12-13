"""Smoke test: the server module imports against the installed MCP SDK and registers the tools."""

import asyncio

from gwmp.server import create_server


def test_tools_registered():
    server = create_server()
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {"list_profiles", "search_gmail_messages", "send_gmail_message", "draft_gmail_message",
            "update_gmail_draft", "get_gmail_message_content", "get_gmail_messages_content_batch",
            "get_gmail_thread_content", "get_gmail_attachment_content", "get_drive_file_download_url",
            "batch_delete_gmail_messages", "delete_gmail_messages_by_query", "list_gmail_labels",
            "manage_gmail_label", "modify_gmail_message_labels", "batch_modify_gmail_message_labels",
            "list_gmail_filters", "manage_gmail_filter", "get_gmail_threads_content_batch"} <= names
    # The injected MCP context must never leak into a tool's input schema.
    assert all("ctx" not in (t.input_schema or {}).get("properties", {}) for t in tools)
