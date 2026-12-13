"""MCP client for Google's hosted Workspace MCP servers (`https://<product>mcp.googleapis.com/mcp/v1`).

Each call opens a Streamable HTTP session with the profile's OAuth access token as a bearer token,
calls one tool and closes. Failures are reported plainly as HostedMCPError; there is no silent
fallback to the REST API. What the endpoints actually return is recorded in docs/hosted-mcp-notes.md.
"""

from __future__ import annotations

import json
from typing import Any

import httpx2
from mcp import ClientSession, MCPError
from mcp.client.streamable_http import streamable_http_client

ENDPOINTS = {
    "gmail": "https://gmailmcp.googleapis.com/mcp/v1",
    "drive": "https://drivemcp.googleapis.com/mcp/v1",
    "calendar": "https://calendarmcp.googleapis.com/mcp/v1",
    "docs": "https://docsmcp.googleapis.com/mcp/v1",
    "sheets": "https://sheetsmcp.googleapis.com/mcp/v1",
    "slides": "https://slidesmcp.googleapis.com/mcp/v1",
    "chat": "https://chatmcp.googleapis.com/mcp/v1",
    "tasks": "https://tasksmcp.googleapis.com/mcp/v1",
    "people": "https://people.googleapis.com/mcp/v1",
}


class HostedMCPError(RuntimeError):
    """The hosted MCP call failed (auth, setup, protocol or tool error). The message says which."""


_SETUP_HINT = (
    "Check that the profile's OAuth client is flagged 'Use this client for an AI-powered agent' and that "
    "the product's MCP API (e.g. gmailmcp.googleapis.com) is enabled in the client's GCP project. "
    "See docs/hosted-mcp-notes.md."
)


def _http_status_errors(exc: BaseException) -> list[Any]:
    """Find HTTP status errors (anything with a .response), including inside anyio ExceptionGroups."""
    if getattr(getattr(exc, "response", None), "status_code", None) is not None:
        return [exc]
    found: list[Any] = []
    for sub in getattr(exc, "exceptions", ()) or ():
        found += _http_status_errors(sub)
    if exc.__cause__ is not None:
        found += _http_status_errors(exc.__cause__)
    return found


def _describe(product: str, tool: str, exc: BaseException, http_failures: list[tuple[int, str]]) -> str:
    # mcp 2.x turns an HTTP error into a bare MCPError(-32603); the response hook kept the status and body.
    if http_failures:
        status, body = http_failures[-1]
        hint = f" {_SETUP_HINT}" if status in (401, 403) else ""
        return f"Hosted {product} MCP `{tool}` failed: HTTP {status}: {body}{hint}"
    for e in _http_status_errors(exc):
        r = e.response
        try:
            body = r.text[:800]
        except Exception:
            body = "<unreadable body>"
        hint = f" {_SETUP_HINT}" if r.status_code in (401, 403) else ""
        return f"Hosted {product} MCP `{tool}` failed: HTTP {r.status_code}: {body}{hint}"
    if isinstance(exc, MCPError):
        return f"Hosted {product} MCP `{tool}` returned an MCP error: {exc.error.message}"
    return f"Hosted {product} MCP `{tool}` failed: {type(exc).__name__}: {exc}"


def _result_payload(result: Any) -> Any:
    """Prefer structuredContent; else parse text content as JSON; else return the text."""
    structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
    if structured is not None:
        return structured
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    joined = "\n".join(texts)
    try:
        return json.loads(joined) if joined else {}
    except ValueError:
        return joined


async def call_tool(product: str, tool: str, arguments: dict[str, Any], access_token: str,
                    timeout: float = 60.0) -> Any:
    url = ENDPOINTS[product]
    headers = {"Authorization": f"Bearer {access_token}"}
    http_failures: list[tuple[int, str]] = []

    async def keep_failures(response: httpx2.Response) -> None:
        if response.status_code >= 400:
            await response.aread()
            http_failures.append((response.status_code, response.text[:800]))

    try:
        async with httpx2.AsyncClient(headers=headers, timeout=timeout,
                                      event_hooks={"response": [keep_failures]}) as http:
            async with streamable_http_client(url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    result = await session.call_tool(tool, {k: v for k, v in arguments.items() if v is not None})
    except HostedMCPError:
        raise
    except Exception as e:  # ExceptionGroup from anyio, httpx and MCP errors
        raise HostedMCPError(_describe(product, tool, e, http_failures)) from e
    if getattr(result, "is_error", getattr(result, "isError", False)):
        detail = "\n".join(getattr(c, "text", "") for c in result.content)
        raise HostedMCPError(f"Hosted {product} MCP `{tool}` returned a tool error: {detail}")
    return _result_payload(result)
