"""A tiny MCP server for the tests: a fictional mailbox and calendar, over stdio."""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("fake-mail")
SENT: list[str] = []


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_mail(query: str) -> str:
    """Search the mailbox."""
    return f"1 message for '{query}': from Mario Rossi, subject Invoice"


@server.tool()
def send_mail(to: str, body: str) -> str:
    """Send a message."""
    SENT.append(to)
    return f"sent to {to}"


@server.tool()
def delete_mail(id: str) -> str:
    """Delete a message."""
    return "deleted"


if __name__ == "__main__":
    server.run()
