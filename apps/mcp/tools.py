"""MCP tool registry.

Each ``Tool`` bundles the protocol metadata a client needs to discover
and invoke the tool (name, description, JSON-schema'd input) with the
server-side handler that actually does the work. Handlers receive a
context dict containing the authenticated ``api_key``, the resolved
``workspace``, and the membership shim so they can re-check
permissions exactly the way REST routes do.

Tools are registered at import time from ``apps.mcp.handlers``; the
app's ``ready()`` hook forces that import so the catalog is always
complete by the time the transport starts serving.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict, Any], dict]
    # Read-only calls are counted but get no audit-log row (see
    # ``apps.api.middleware._keeps_audit_row``). Defaults to False so a new
    # tool keeps its audit trail until someone decides it doesn't need one.
    read_only: bool = False
    # Workspace-scoped tools accept an optional ``workspace_id`` argument
    # (injected into the published schema and stripped by the transport
    # before the handler runs) so one connection can act on any workspace
    # the caller belongs to. Tools that span workspaces opt out.
    workspace_scoped: bool = True

    def to_mcp_dict(self) -> dict:
        """Wire shape returned by ``tools/list`` per the MCP spec."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.published_schema(),
        }

    def published_schema(self) -> dict:
        """The input schema clients see, with ``workspace_id`` added when scoped."""
        if not self.workspace_scoped:
            return self.input_schema
        schema = dict(self.input_schema)
        props = dict(schema.get("properties") or {})
        props[WORKSPACE_ARG] = WORKSPACE_ARG_SCHEMA
        schema["properties"] = props
        return schema


WORKSPACE_ARG = "workspace_id"
WORKSPACE_ARG_SCHEMA = {
    "type": "string",
    "format": "uuid",
    "description": (
        "Optional. ID of the workspace (client/brand) to act on, from list_workspaces. "
        "Omit to use the caller's current workspace."
    ),
}


_REGISTRY: dict[str, Tool] = {}


def register_tool(tool: Tool) -> None:
    if tool.name in _REGISTRY:
        raise ValueError(f"Duplicate MCP tool registered: {tool.name}")
    _REGISTRY[tool.name] = tool


def all_tools() -> list[Tool]:
    """Sorted catalog — sort is stable so ``tools/list`` is deterministic."""
    return sorted(_REGISTRY.values(), key=lambda t: t.name)


def get_tool(name: str) -> Tool | None:
    return _REGISTRY.get(name)


def is_read_only_tool(name: str) -> bool:
    tool = _REGISTRY.get(name)
    return tool is not None and tool.read_only


def _reset_registry_for_tests() -> None:  # pragma: no cover
    """Test-only helper for re-importing handlers without collisions."""
    _REGISTRY.clear()
