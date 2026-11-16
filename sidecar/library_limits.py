"""Plan limits for the Library (milestone 6).

Shared by connectors, messaging, MCP servers and skills. The license
token was verified by the frontend when it was stored, so the payload
is only base64url-decoded here, never re-verified — the same rule as
``bots.license_limits``.

Doc plan table (section 9): Free gets Messaging No, MCP servers
Limited, skills marketplace Limited; Pro/Team get Messaging Yes, MCP
Yes, marketplace Yes. "Limited" for MCP means a small count (1 server);
for the marketplace it means the shipped built-in skills only — the
VPS serves no skill packs yet, so there is nothing else to gate.
"""

from __future__ import annotations

from bots import _decode_payload, license_limits as _bots_limits

FREE_MCP_SERVERS = 1


def library_limits(sidecar) -> dict:
    """{"plan", "features", "messaging", "mcp_servers", "read_only",
    "reason", ...}. ``mcp_servers`` is None when unlimited."""
    base = _bots_limits(sidecar)
    claims = _decode_payload((sidecar.read_token() or {}).get("token") or "")
    plan = str(claims.get("plan") or "free").lower()
    features = claims.get("features") or []
    return {
        **base,
        "plan": plan,
        "features": features,
        # Messaging is a Pro/Team feature per the doc plan table.
        "messaging": "messaging" in features or plan in ("pro", "team"),
        # MCP is allowed on every plan; Free is limited to 1 server.
        "mcp_servers": None if plan in ("pro", "team") else FREE_MCP_SERVERS,
    }
