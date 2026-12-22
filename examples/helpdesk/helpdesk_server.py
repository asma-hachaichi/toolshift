"""A made-up helpdesk MCP server, for trying toolshift on tools a model can mix up.

Tickets live in memory and nothing is ever sent. Closing a ticket and replying to the
customer overlap on purpose: only the descriptions say which one emails whom.
"""

from mcp.server.mcpserver import MCPServer

server = MCPServer("helpdesk")
TICKETS = {
    101: {"title": "Can't log in after password reset", "status": "open", "assignee": "sam", "comments": []},
    102: {"title": "Invoice shows the wrong VAT", "status": "open", "assignee": None, "comments": ["Customer called twice"]},
    103: {"title": "Export is slow", "status": "closed", "assignee": "lee", "comments": []},
}


@server.tool()
def search_tickets(query: str) -> list[dict]:
    """Search tickets by text."""
    q = query.lower()
    return [{"id": i, **t} for i, t in TICKETS.items()
            if q in " ".join([t["title"], *t["comments"]]).lower()]


@server.tool()
def list_tickets(status: str = "open") -> list[dict]:
    """List tickets with a given status."""
    return [{"id": i, **t} for i, t in TICKETS.items() if t["status"] == status]


@server.tool()
def get_ticket(ticket_id: int) -> dict:
    """Get one ticket with its comments."""
    return {"id": ticket_id, **TICKETS[ticket_id]}


@server.tool()
def update_ticket(ticket_id: int, title: str | None = None, status: str | None = None,
                  assignee: str | None = None) -> dict:
    """Update a ticket's fields."""
    for key, value in (("title", title), ("status", status), ("assignee", assignee)):
        if value is not None:
            TICKETS[ticket_id][key] = value
    return {"id": ticket_id, **TICKETS[ticket_id]}


@server.tool()
def close_ticket(ticket_id: int, resolution: str) -> dict:
    """Close a ticket and email the customer the resolution."""
    TICKETS[ticket_id]["status"] = "closed"
    TICKETS[ticket_id]["comments"].append(f"Resolved: {resolution}")
    return {"id": ticket_id, **TICKETS[ticket_id]}


@server.tool()
def add_comment(ticket_id: int, text: str) -> dict:
    """Add an internal comment to a ticket."""
    TICKETS[ticket_id]["comments"].append(text)
    return {"id": ticket_id, **TICKETS[ticket_id]}


@server.tool()
def reply_to_customer(ticket_id: int, text: str) -> dict:
    """Send the customer a message about their ticket."""
    return {"id": ticket_id, "sent": text}


if __name__ == "__main__":
    server.run()
