"""The publisher MCP server: read-only tools for the publisher's own admin-UI users.

Served at ``/publisher/mcp`` (``src/app.py``), apart from the buyer server at ``/mcp``. A caller
presents a personal publisher token (``pub_``), created on the admin Users page; the tenant is the
one the ``Host`` names. Every tool reads; none writes.

A separate FastMCP server rather than rows in ``src/core/tools/registry.py``: a registry row
takes a buyer request DTO and becomes an MCP tool, an A2A skill and a REST route at once, and
none of that applies to a publisher user. What the buyer path does once per call is done once
here too, in :func:`_serve`: resolve the caller, run the read, write the audit record, and turn
a failure into the same error body a buyer tool answers with.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers
from mcp.types import ToolAnnotations

from src.core.audit_logger import get_audit_logger
from src.core.resolved_identity import PublisherIdentity, TransportProtocol, resolve_publisher_identity
from src.core.tool_error_logging import AdCPToolError, extract_error_info
from src.core.tools._boundary import failure_response
from src.core.tools._wire import to_wire
from src.services import publisher_reads

logger = logging.getLogger(__name__)

publisher_mcp = FastMCP(name="PublisherAgent")

_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _failure(tool_name: str, exc: Exception) -> AdCPToolError:
    """The MCP failure for *exc*: the error body a buyer tool answers with, raised as MCP's failure marker."""
    return AdCPToolError(to_wire(failure_response(TransportProtocol.MCP, tool_name, exc)))


def _audit(identity: PublisherIdentity, tool_name: str, error_code: str | None) -> None:
    """One audit record per call by a resolved caller: who, which tool, and the error code of a failure.

    No Slack notification: every call is a read, and a user repeating a failing one would flood
    the tenant's audit channel.
    """
    get_audit_logger("publisher_mcp", identity.tenant_id).log_operation(
        operation=tool_name,
        principal_name=identity.email,
        principal_id=identity.user_id,
        adapter_id="",
        success=error_code is None,
        details={"user_id": identity.user_id, "role": identity.role, "error_code": error_code},
        error=error_code,
        notify=False,
    )


def _serve(tool_name: str, read: Callable[[PublisherIdentity], dict[str, Any]]) -> dict[str, Any]:
    """Resolve the caller from the request headers, run *read* for them, audit the call, and return the result.

    A refused credential is answered before anything runs and is not audited: no user is known,
    and for a wrong host no tenant either. The boundary's failure recorder logs it.
    """
    try:
        identity = resolve_publisher_identity(get_http_headers(include_all=True))
    except Exception as exc:
        raise _failure(tool_name, exc) from exc
    try:
        result = read(identity)
    except Exception as exc:
        failure = _failure(tool_name, exc)
        _audit(identity, tool_name, extract_error_info(failure)[0])
        raise failure from exc
    _audit(identity, tool_name, None)
    return result


@publisher_mcp.tool(annotations=_READ_ONLY)
def get_setup_status() -> dict[str, Any]:
    """The tenant's setup checklist: overall progress, whether it is ready for orders, and each task's state."""
    return _serve("get_setup_status", lambda identity: publisher_reads.setup_status(identity.tenant_id))


@publisher_mcp.tool(annotations=_READ_ONLY)
def list_products() -> dict[str, Any]:
    """Every product of the tenant, each with `offered` and, when buyers are not offered it, `not_offered_reason`."""
    return _serve("list_products", lambda identity: publisher_reads.list_products(identity.tenant_id))


@publisher_mcp.tool(annotations=_READ_ONLY)
def get_product(product_id: str) -> dict[str, Any]:
    """One product of the tenant in detail: pricing, publisher properties, formats and offer status."""
    return _serve("get_product", lambda identity: publisher_reads.get_product(identity.tenant_id, product_id))
