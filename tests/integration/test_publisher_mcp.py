"""The publisher MCP server at /publisher/mcp: read-only tools for a tenant's admin-UI users.

Driven over HTTP through the real app, so the mount, the token resolver, the 401 lift
(``AuthChallengeResponder``) and the audit record are all on the path. BDD does not reach this
server: it is not an AdCP agent, and its caller is a publisher user rather than a buyer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.core.credentials import hash_token, mint_publisher_token, mint_token
from src.core.database.models import AuditLog, PublisherToken
from tests.helpers.admin_session import tenant_user_client
from tests.helpers.credentials import credential_headers
from tests.helpers.envelope_assertions import assert_envelope_shape

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

TENANT_A = "pubmcp_a"
TENANT_B = "pubmcp_b"
HOST_A = "pubmcp-a.example.com"
HOST_B = "pubmcp-b.example.com"
PUBLISHER_PATH = "/publisher/mcp"
BUYER_PATH = "/mcp"
PUBLISHER_TOOLS = {"get_setup_status", "list_products", "get_product"}
UNAUTHORIZED_DOMAIN = "not-authorized.example.com"
AD_SERVER_SETTING = "pubmcp-ad-server-setting-7f3a"
#: What a streamable-HTTP MCP client sends with every POST.
MCP_ACCEPT = "application/json, text/event-stream"


@pytest.fixture
def env(integration_db):
    from tests.factories import TenantFactory
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv(tenant_id=TENANT_A) as env:
        env.tenants = {
            TENANT_A: TenantFactory(tenant_id=TENANT_A, virtual_host=HOST_A),
            TENANT_B: TenantFactory(tenant_id=TENANT_B, virtual_host=HOST_B),
        }
        yield env


@pytest.fixture
def client(env) -> Iterator[Any]:
    from starlette.testclient import TestClient

    from src.app import app
    from tests.helpers.app_state import preserved_global_app_state

    with preserved_global_app_state(), TestClient(app) as test_client:
        yield test_client


def _token(env, *, tenant_id: str = TENANT_A, role: str = "manager", is_active: bool = True, **row: Any) -> str:
    """The plaintext of a fresh token held by a new user of *tenant_id*; *row* overrides token columns."""
    return _user_and_token(env, tenant_id=tenant_id, role=role, is_active=is_active, **row)[1]


def _user_and_token(
    env, *, tenant_id: str = TENANT_A, role: str = "manager", is_active: bool = True, **row: Any
) -> tuple[Any, str]:
    """A new user of *tenant_id* and the plaintext of the fresh token they hold."""
    from tests.factories import PublisherTokenFactory, UserFactory

    user = UserFactory(tenant=env.tenants[tenant_id], role=role, is_active=is_active)
    token = mint_publisher_token()
    PublisherTokenFactory(user=user, token=token, **row)
    return user, token


def _publisher_audit_rows(env) -> list[AuditLog]:
    session = env.get_session()
    session.expire_all()
    rows = session.scalars(select(AuditLog).filter_by(tenant_id=TENANT_A).order_by(AuditLog.log_id)).all()
    return [row for row in rows if row.operation.startswith("publisher")]


def _token_row(env, token: str) -> PublisherToken:
    session = env.get_session()
    session.expire_all()
    return session.scalars(select(PublisherToken).filter_by(token_hash=hash_token(token))).one()


def _post(client, path: str, method: str, params: dict[str, Any], headers: dict[str, str]):
    frame = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post(
        path,
        json=frame,
        headers={**headers, "Accept": MCP_ACCEPT},
    )


def _call(client, tool: str, headers: dict[str, str], path: str = PUBLISHER_PATH, **arguments: Any):
    """``(HTTP response, tool result)`` of one ``tools/call``."""
    response = _post(client, path, "tools/call", {"name": tool, "arguments": arguments}, headers)
    return response, response.json()["result"]


def _envelope(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is True, result
    return json.loads(result["content"][0]["text"])


def _tool_names(client, path: str) -> set[str]:
    response = _post(client, path, "tools/list", {}, {})
    assert response.status_code == 200
    return {tool["name"] for tool in response.json()["result"]["tools"]}


# --- refusals ---------------------------------------------------------------------------------


def _assert_refused(response, result, code: str) -> None:
    assert response.status_code == 401
    assert_envelope_shape(_envelope(result), code, recovery="terminal" if code == "AUTH_INVALID" else "correctable")


def test_no_token_is_auth_missing(env, client):
    response, result = _call(client, "list_products", credential_headers(host=HOST_A))
    _assert_refused(response, result, "AUTH_MISSING")


def test_unknown_token_is_auth_invalid(env, client):
    response, result = _call(client, "list_products", credential_headers(token=mint_publisher_token(), host=HOST_A))
    _assert_refused(response, result, "AUTH_INVALID")


def test_expired_token_is_auth_invalid(env, client):
    past = datetime.now(UTC) - timedelta(days=100)
    token = _token(env, created_at=past, expires_at=past + PublisherToken.LIFETIME)
    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))
    _assert_refused(response, result, "AUTH_INVALID")


def test_a_refused_call_is_not_audited_and_does_not_record_use(env, client):
    past = datetime.now(UTC) - timedelta(days=100)
    used_at = past + timedelta(days=1)
    token = _token(env, created_at=past, expires_at=past + PublisherToken.LIFETIME, last_used_at=used_at)

    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))

    _assert_refused(response, result, "AUTH_INVALID")
    assert _publisher_audit_rows(env) == []
    assert _token_row(env, token).last_used_at == used_at


def test_token_of_a_deleted_user_is_auth_invalid(env, client):
    user, token = _user_and_token(env)
    session = env.get_session()
    session.delete(user)
    session.commit()

    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))

    _assert_refused(response, result, "AUTH_INVALID")


def test_a_valid_token_at_a_host_no_tenant_serves_is_tenant_undefined(env, client):
    token = _token(env)

    response, result = _call(client, "list_products", credential_headers(token=token, host="nobody.example.com"))

    assert response.status_code == 200
    assert_envelope_shape(_envelope(result), "TENANT_UNDEFINED", recovery="terminal")


def test_token_of_an_inactive_user_is_auth_invalid(env, client):
    token = _token(env, is_active=False)
    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))
    _assert_refused(response, result, "AUTH_INVALID")


def test_token_of_a_viewer_is_auth_invalid(env, client):
    token = _token(env, role="viewer")
    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))
    _assert_refused(response, result, "AUTH_INVALID")


def test_tenant_a_token_at_the_host_of_tenant_b_is_auth_invalid(env, client):
    token = _token(env, tenant_id=TENANT_A)
    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_B))
    _assert_refused(response, result, "AUTH_INVALID")


def test_the_tenant_header_does_not_name_the_tenant(env, client):
    """The tenant comes from the Host alone: a tenant A token with a tenant A header at host B is refused."""
    token = _token(env, tenant_id=TENANT_A)
    headers = credential_headers(token=token, tenant=TENANT_A, host=HOST_B, host_resolves_nothing=True)
    response, result = _call(client, "list_products", headers)
    _assert_refused(response, result, "AUTH_INVALID")


def test_a_buyer_token_is_refused_by_the_publisher_server(env, client):
    response, result = _call(client, "list_products", credential_headers(token=mint_token(), host=HOST_A))
    _assert_refused(response, result, "AUTH_INVALID")


def test_a_publisher_token_is_refused_by_the_buyer_server(env, client):
    token = _token(env)
    response, result = _call(client, "get_adcp_capabilities", credential_headers(token=token, host=HOST_A), BUYER_PATH)
    _assert_refused(response, result, "AUTH_INVALID")


# --- the two servers are apart -----------------------------------------------------------------


def test_publisher_tools_are_only_on_the_publisher_server(env, client):
    from src.core.tools.registry import TOOLS

    publisher = _tool_names(client, PUBLISHER_PATH)
    buyer = _tool_names(client, BUYER_PATH)

    assert publisher == PUBLISHER_TOOLS
    assert buyer == set(TOOLS)
    assert not publisher & buyer


# --- the tools ---------------------------------------------------------------------------------


def _seed_products(env) -> None:
    from tests.factories import ProductFactory

    tenant_a = env.tenants[TENANT_A]
    ProductFactory(
        tenant=tenant_a,
        product_id="pa_offered",
        name="Offered",
        implementation_config={"ad_server_setting": AD_SERVER_SETTING},
    )
    ProductFactory(
        tenant=tenant_a,
        product_id="pa_unauthorized",
        name="Unauthorized",
        properties=[{"publisher_domain": UNAUTHORIZED_DOMAIN, "selection_type": "all"}],
    )
    ProductFactory(
        tenant=tenant_a, product_id="pa_archived", name="Archived", archived_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    ProductFactory(tenant=env.tenants[TENANT_B], product_id="pb_other", name="Other tenant")


def test_list_products_marks_what_buyers_are_offered(env, client):
    _seed_products(env)
    token = _token(env)

    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))

    assert response.status_code == 200
    assert result.get("isError") is not True, result
    products = {product["product_id"]: product for product in result["structuredContent"]["products"]}
    assert set(products) == {"pa_offered", "pa_unauthorized", "pa_archived"}
    assert products["pa_offered"]["offered"] is True
    assert products["pa_offered"]["not_offered_reason"] is None
    assert products["pa_unauthorized"]["offered"] is False
    assert "adagents.json" in products["pa_unauthorized"]["not_offered_reason"]
    assert products["pa_archived"]["archived_at"] == "2026-01-02T00:00:00+00:00"


def test_get_product_returns_one_product_without_its_ad_server_settings(env, client):
    _seed_products(env)
    token = _token(env)

    response, result = _call(
        client, "get_product", credential_headers(token=token, host=HOST_A), product_id="pa_offered"
    )

    assert response.status_code == 200
    product = result["structuredContent"]
    assert product["product_id"] == "pa_offered"
    assert product["name"] == "Offered"
    assert product["offered"] is True
    assert [entry["publisher_domain"] for entry in product["publisher_properties"]] == ["publisher.psatest.com"]
    assert "implementation_config" not in product


def test_no_answer_carries_a_products_ad_server_settings(env, client):
    _seed_products(env)
    headers = credential_headers(token=_token(env), host=HOST_A)

    _, one = _call(client, "get_product", headers, product_id="pa_offered")
    _, listed = _call(client, "list_products", headers)

    for result in (one, listed):
        assert result.get("isError") is not True, result
        answer = json.dumps(result)
        assert "implementation_config" not in answer
        assert AD_SERVER_SETTING not in answer


def test_a_tenant_a_token_cannot_read_a_tenant_b_product(env, client):
    _seed_products(env)
    token = _token(env)

    response, result = _call(client, "get_product", credential_headers(token=token, host=HOST_A), product_id="pb_other")

    assert response.status_code == 200
    assert_envelope_shape(_envelope(result), "PRODUCT_NOT_FOUND", recovery="correctable", field="product_id")


def test_get_setup_status_returns_the_checklist_of_the_callers_tenant(env, client):
    from tests.factories import PrincipalFactory

    PrincipalFactory(tenant=env.tenants[TENANT_A])
    token = _token(env)

    response, result = _call(client, "get_setup_status", credential_headers(token=token, host=HOST_A))

    assert response.status_code == 200
    status = result["structuredContent"]
    tasks = status["critical"] + status["recommended"] + status["optional"]
    assert status["total_count"] == len(tasks) > 0
    assert status["completed_count"] == sum(task["is_complete"] for task in tasks)
    assert status["ready_for_orders"] is all(task["is_complete"] for task in status["critical"])
    principals = next(task for task in tasks if task["key"] == "principals_created")
    assert principals["is_complete"] is True
    assert principals["action_url"].startswith(f"/tenant/{TENANT_A}/")


# --- use record, audit, and the token's secrecy ----------------------------------------------


def test_a_call_records_last_used_at_at_most_once_a_minute(env, client):
    fresh = _token(env)
    recent = datetime.now(UTC) - timedelta(seconds=10)
    recently_used = _token(env, last_used_at=recent)
    long_ago = datetime.now(UTC) - timedelta(minutes=5)
    used_long_ago = _token(env, last_used_at=long_ago)

    for token in (fresh, recently_used, used_long_ago):
        _call(client, "get_setup_status", credential_headers(token=token, host=HOST_A))

    assert _token_row(env, fresh).last_used_at is not None
    assert _token_row(env, recently_used).last_used_at == recent
    assert _token_row(env, used_long_ago).last_used_at > long_ago


def test_each_call_is_audited_and_the_token_appears_nowhere(env, client, caplog):
    _seed_products(env)
    token = _token(env)
    headers = credential_headers(token=token, host=HOST_A)

    with caplog.at_level(logging.DEBUG):
        _, listed = _call(client, "list_products", headers)
        _, missing = _call(client, "get_product", headers, product_id="pb_other")

    rows = _publisher_audit_rows(env)
    recorded = [(row.operation, row.success, row.error_message) for row in rows]
    assert recorded == [
        ("publisher_mcp.list_products", True, None),
        ("publisher_mcp.get_product", False, "PRODUCT_NOT_FOUND"),
    ]
    for row in rows:
        assert token not in json.dumps(row.details or {})
    assert token not in json.dumps(listed)
    assert token not in json.dumps(missing)
    assert token not in caplog.text


def test_a_failed_call_is_audited_without_a_slack_notification(env, client):
    """A user repeating a failing read must not flood the tenant's Slack audit channel."""
    from src.services.slack_notifier import SlackNotifier

    _seed_products(env)
    headers = credential_headers(token=_token(env), host=HOST_A)

    with patch.object(SlackNotifier, "notify_audit_log") as notify_audit_log:
        _, missing = _call(client, "get_product", headers, product_id="pb_other")

    assert_envelope_shape(_envelope(missing), "PRODUCT_NOT_FOUND", recovery="correctable", field="product_id")
    recorded = [(row.operation, row.success, row.error_message) for row in _publisher_audit_rows(env)]
    assert recorded == [("publisher_mcp.get_product", False, "PRODUCT_NOT_FOUND")]
    notify_audit_log.assert_not_called()


def test_recording_use_of_a_token_deleted_meanwhile_raises_nothing(env):
    """A token revoked between its lookup and the use record: the record writes nothing and the unit commits."""
    from src.core.database.repositories.uow import TenantConfigUoW

    user, token = _user_and_token(env)

    def revoke() -> None:
        with TenantConfigUoW(TENANT_A) as uow:
            assert uow.tenant_config is not None
            assert uow.tenant_config.revoke_publisher_token(user.user_id)

    with TenantConfigUoW(TENANT_A) as uow:
        assert uow.tenant_config is not None
        found = uow.tenant_config.find_publisher_token(hash_token(token))
        assert found is not None
        # Another request revokes the token; the scoped session is per thread, so this is its own unit.
        revoker = threading.Thread(target=revoke)
        revoker.start()
        revoker.join()
        uow.tenant_config.touch_publisher_token(found[0], datetime.now(UTC))

    session = env.get_session()
    session.expire_all()
    assert session.scalars(select(PublisherToken).filter_by(token_hash=hash_token(token))).first() is None


# --- the protocol around the tools -------------------------------------------------------------
#
# What an MCP client meets before and around a tool call: the handshake, the tool catalogue,
# the methods this server does not serve, and the HTTP answers. JSON-RPC 2.0 codes: -32601
# "Method not found", -32700 "Parse error".

BOTH_PATHS = pytest.mark.parametrize("path", [PUBLISHER_PATH, f"{PUBLISHER_PATH}/"])
INITIALIZE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "pubmcp-test-client", "version": "1"},
}
READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


@BOTH_PATHS
def test_initialize_needs_no_token_and_announces_tools(env, client, path):
    response = _post(client, path, "initialize", INITIALIZE, credential_headers(host=HOST_A))

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["serverInfo"]["name"] == "PublisherAgent"
    assert isinstance(result["serverInfo"]["version"], str) and result["serverInfo"]["version"]
    assert result["protocolVersion"] == INITIALIZE["protocolVersion"]
    assert "tools" in result["capabilities"]


def test_tools_list_declares_three_read_only_tools_and_what_each_takes(env, client):
    response = _post(client, PUBLISHER_PATH, "tools/list", {}, credential_headers(host=HOST_A))

    assert response.status_code == 200
    tools = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
    assert set(tools) == PUBLISHER_TOOLS
    for tool in tools.values():
        assert tool["description"], tool["name"]
        assert tool["annotations"] == READ_ONLY_ANNOTATIONS, tool["name"]
        assert tool["inputSchema"]["additionalProperties"] is False, tool["name"]
    assert tools["get_product"]["inputSchema"]["properties"] == {"product_id": {"type": "string"}}
    assert tools["get_product"]["inputSchema"]["required"] == ["product_id"]
    for name in ("get_setup_status", "list_products"):
        assert tools[name]["inputSchema"]["properties"] == {}
        assert "required" not in tools[name]["inputSchema"]


def test_the_server_holds_no_resources_and_no_prompts(env, client):
    headers = credential_headers(token=_token(env), host=HOST_A)

    resources = _post(client, PUBLISHER_PATH, "resources/list", {}, headers)
    prompts = _post(client, PUBLISHER_PATH, "prompts/list", {}, headers)

    assert (resources.status_code, resources.json()["result"]["resources"]) == (200, [])
    assert (prompts.status_code, prompts.json()["result"]["prompts"]) == (200, [])


def test_an_unknown_method_is_method_not_found(env, client):
    response = _post(client, PUBLISHER_PATH, "publisher/delete_everything", {}, credential_headers(host=HOST_A))

    assert response.status_code == 200
    body = response.json()
    assert "result" not in body
    assert (body["id"], body["error"]["code"]) == (1, -32601)


def test_a_body_that_is_not_json_is_a_parse_error(env, client):
    headers = {**credential_headers(host=HOST_A), "Accept": MCP_ACCEPT, "Content-Type": "application/json"}

    response = client.post(PUBLISHER_PATH, content=b'{"jsonrpc": "2.0", "id": 1, "method": ', headers=headers)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700


@BOTH_PATHS
def test_a_get_is_not_allowed(env, client, path):
    """The server is stateless and answers in JSON, so it opens no SSE stream for a GET."""
    response = client.get(path, headers={**credential_headers(token=_token(env), host=HOST_A), "Accept": MCP_ACCEPT})

    assert response.status_code == 405
    assert "POST" in response.headers["Allow"]


@BOTH_PATHS
def test_a_tool_answers_at_both_spellings_of_the_path(env, client, path):
    _seed_products(env)

    response, result = _call(client, "list_products", credential_headers(token=_token(env), host=HOST_A), path)

    assert response.status_code == 200
    assert result.get("isError") is not True, result
    listed = {product["product_id"] for product in result["structuredContent"]["products"]}
    assert listed == {"pa_offered", "pa_unauthorized", "pa_archived"}


def _tool_error_text(response, result: dict[str, Any]) -> str:
    """The text of a tool call MCP itself refused: HTTP 200, ``isError``, no structured result."""
    assert response.status_code == 200
    assert result["isError"] is True, result
    assert "structuredContent" not in result
    return result["content"][0]["text"]


def test_an_unknown_tool_is_a_tool_error_that_names_it(env, client):
    response, result = _call(client, "delete_product", credential_headers(token=_token(env), host=HOST_A))

    assert "delete_product" in _tool_error_text(response, result)
    assert _publisher_audit_rows(env) == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_product", {}),
        ("get_product", {"product_id": 7}),
        ("get_product", {"product_id": ["pa_offered"]}),
        ("list_products", {"product_id": "pa_offered"}),
    ],
    ids=["missing", "a-number", "a-list", "not-declared"],
)
def test_arguments_outside_the_input_schema_are_refused_before_the_read(env, client, tool, arguments):
    """The refusal names the argument, and no read runs: nothing is audited."""
    _seed_products(env)

    response, result = _call(client, tool, credential_headers(token=_token(env), host=HOST_A), **arguments)

    assert "product_id" in _tool_error_text(response, result)
    assert _publisher_audit_rows(env) == []


@pytest.mark.parametrize(
    ("presented", "code", "challenge"),
    [(None, "AUTH_MISSING", "Bearer"), ("unknown", "AUTH_INVALID", 'Bearer error="invalid_token"')],
    ids=["no-token", "unknown-token"],
)
def test_a_refusal_is_a_401_with_a_bearer_challenge_and_a_json_rpc_body(env, client, presented, code, challenge):
    token = mint_publisher_token() if presented else None

    response, result = _call(client, "list_products", credential_headers(token=token, host=HOST_A))

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == challenge
    assert response.headers["Content-Type"].startswith("application/json")
    body = response.json()
    assert (body["jsonrpc"], body["id"]) == ("2.0", 1)
    assert "structuredContent" not in result
    _assert_refused(response, result, code)


# --- a real MCP client -------------------------------------------------------------------------


def _with_mcp_client(token: str, use: Callable[[Any], Awaitable[Any]]) -> Any:
    """Run *use* with a connected fastmcp ``Client`` that speaks streamable HTTP to the real app.

    The client is the library's own: it sends ``initialize``, ``notifications/initialized`` and
    each request itself. Only the socket is replaced, by httpx's ASGI transport, so a request
    goes through the mount, ``AuthChallengeResponder`` and the resolver as one from the network
    does. The app lifespan runs in the same event loop, because the MCP session manager starts
    there. The server is stateless, so the client opens no standing GET stream, which the ASGI
    transport would buffer forever (the obstacle ``IntegrationEnv._run_mcp_over_http`` names
    for a session-holding server).
    """
    import httpx2
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from src.app import app
    from tests.helpers.app_state import preserved_global_app_state

    def in_process_http(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **options)

    async def session() -> Any:
        async with app.router.lifespan_context(app):
            transport = StreamableHttpTransport(
                f"http://{HOST_A}{PUBLISHER_PATH}", auth=token, httpx_client_factory=in_process_http
            )
            async with Client(transport) as mcp_client:
                return await use(mcp_client)

    with preserved_global_app_state():
        return asyncio.run(session())


def _client_reads(env, tool: str, **arguments: Any) -> dict[str, Any]:
    """Connect as an MCP client with a fresh token, list the tools, call *tool*; its structured result."""

    async def discover_and_call(mcp_client: Any) -> tuple[str, set[str], Any]:
        tools = await mcp_client.list_tools()
        result = await mcp_client.call_tool(tool, arguments)
        return mcp_client.server_info.name, {listed.name for listed in tools}, result

    server_name, tool_names, result = _with_mcp_client(_token(env), discover_and_call)

    assert server_name == "PublisherAgent"
    assert tool_names == PUBLISHER_TOOLS
    assert result.is_error is False
    return result.structured_content


def test_an_mcp_client_reads_the_setup_status(env):
    status = _client_reads(env, "get_setup_status")

    tasks = status["critical"] + status["recommended"] + status["optional"]
    assert status["total_count"] == len(tasks) > 0
    assert {task["key"] for task in tasks} >= {"currency_limits", "principals_created"}


def test_an_mcp_client_lists_the_products(env):
    _seed_products(env)

    listed = _client_reads(env, "list_products")

    # The list is ordered by product id.
    assert [product["product_id"] for product in listed["products"]] == ["pa_archived", "pa_offered", "pa_unauthorized"]


def test_an_mcp_client_reads_one_product(env):
    _seed_products(env)

    product = _client_reads(env, "get_product", product_id="pa_offered")

    assert (product["product_id"], product["name"], product["offered"]) == ("pa_offered", "Offered", True)


def test_an_mcp_client_is_told_a_product_is_not_found(env):
    async def call_missing(mcp_client: Any) -> Any:
        return await mcp_client.call_tool("get_product", {"product_id": "pb_other"}, raise_on_error=False)

    _seed_products(env)

    result = _with_mcp_client(_token(env), call_missing)

    assert result.is_error is True
    envelope = json.loads(result.content[0].text)
    assert_envelope_shape(envelope, "PRODUCT_NOT_FOUND", recovery="correctable", field="product_id")


def test_an_mcp_client_with_a_refused_token_gets_an_mcp_error_and_no_result(env):
    """The 401 is an HTTP-level refusal: the client library raises, so the AdCP envelope in the body is not read.

    ``initialize`` resolves nobody, so the handshake with the same token succeeds first.
    """
    from mcp.shared.exceptions import MCPError

    async def call_refused(mcp_client: Any) -> None:
        with pytest.raises(MCPError):
            await mcp_client.call_tool("list_products", {}, raise_on_error=False)

    async def call_served(mcp_client: Any) -> Any:
        return await mcp_client.call_tool("list_products", {}, raise_on_error=False)

    _with_mcp_client(mint_publisher_token(), call_refused)
    # The error the library raises names no cause, so the control shows it is the token:
    # the same call on the same connection set-up is served for a token the tenant knows.
    assert _with_mcp_client(_token(env), call_served).is_error is False


# --- what each tool answers --------------------------------------------------------------------

SUMMARY_FIELDS = {"product_id", "name", "description", "delivery_type", "archived_at", "offered", "not_offered_reason"}
DETAIL_FIELDS = SUMMARY_FIELDS | {
    "pricing_options",
    "publisher_properties",
    "format_ids",
    "format_options",
    "countries",
    "channels",
    "is_dynamic",
    "expires_at",
}
OTHER_PUBLISHER = "pubmcp-other-publisher.psatest.com"


def _listed(env, client) -> dict[str, dict[str, Any]]:
    response, result = _call(client, "list_products", credential_headers(token=_token(env), host=HOST_A))
    assert response.status_code == 200
    assert result.get("isError") is not True, result
    return {product["product_id"]: product for product in result["structuredContent"]["products"]}


def test_a_tenant_without_products_lists_none(env, client):
    from tests.factories import ProductFactory

    ProductFactory(tenant=env.tenants[TENANT_B], product_id="pb_only")

    assert _listed(env, client) == {}


def test_every_listed_product_carries_exactly_the_summary_fields(env, client):
    _seed_products(env)

    products = _listed(env, client)

    assert len(products) == 3
    for product in products.values():
        assert set(product) == SUMMARY_FIELDS, product["product_id"]
        assert isinstance(product["name"], str)
        assert isinstance(product["description"], str | None)
        assert product["delivery_type"] in {"guaranteed", "non_guaranteed"}
        assert isinstance(product["offered"], bool)
        assert product["offered"] is (product["not_offered_reason"] is None)
    assert products["pa_offered"]["archived_at"] is None
    assert products["pa_archived"]["archived_at"] == "2026-01-02T00:00:00+00:00"


def _product_selling_no_authorized_property(tenant: Any) -> None:
    from tests.factories import ProductFactory

    ProductFactory(
        tenant=tenant,
        product_id="pa_not_offered",
        properties=[{"publisher_domain": UNAUTHORIZED_DOMAIN, "selection_type": "all"}],
    )


def _product_with_an_option_no_catalog_has(tenant: Any) -> None:
    from tests.factories import ProductFactory
    from tests.factories.product import DEFAULT_PUBLISHER_DOMAIN

    ProductFactory(
        tenant=tenant,
        product_id="pa_not_offered",
        format_options=[{"publisher_domain": DEFAULT_PUBLISHER_DOMAIN, "format_option_id": "pubmcp_missing"}],
    )


def _product_with_an_option_of_a_publisher_it_does_not_sell(tenant: Any) -> None:
    from tests.factories import ProductFactory

    ProductFactory(
        tenant=tenant,
        product_id="pa_not_offered",
        format_options=[
            {
                "publisher_domain": OTHER_PUBLISHER,
                "format_option_id": "pubmcp_elsewhere",
                "format_kind": "image",
                "params": {"width": 300, "height": 250},
            }
        ],
    )


def _product_with_an_option_for_none_of_its_properties(tenant: Any) -> None:
    from tests.factories import ProductFactory
    from tests.factories.product import DEFAULT_PUBLISHER_DOMAIN
    from tests.factories.publisher import declare_format_options

    declare_format_options(
        tenant,
        DEFAULT_PUBLISHER_DOMAIN,
        [
            {
                "format_option_id": "pubmcp_scoped",
                "format_kind": "image",
                "params": {"width": 300, "height": 250},
                "applies_to_property_ids": ["pubmcp_property_not_sold"],
            }
        ],
    )
    ProductFactory(
        tenant=tenant,
        product_id="pa_not_offered",
        format_options=[{"publisher_domain": DEFAULT_PUBLISHER_DOMAIN, "format_option_id": "pubmcp_scoped"}],
    )


@pytest.mark.parametrize(
    ("seed", "reason"),
    [
        (_product_selling_no_authorized_property, "names no property a publisher's adagents.json authorizes"),
        (_product_with_an_option_no_catalog_has, "'pubmcp_missing' of publisher.psatest.com is not in the format"),
        (_product_with_an_option_of_a_publisher_it_does_not_sell, "a publisher this product does not sell"),
        (_product_with_an_option_for_none_of_its_properties, "applies to none of the properties this product sells"),
    ],
    ids=["no-authorized-property", "option-not-in-catalog", "option-of-unsold-publisher", "option-out-of-scope"],
)
def test_each_reason_buyers_are_not_offered_a_product_is_reported(env, client, seed, reason):
    """The four refusals ``offer_refusal`` can give (``src/core/database/repositories/product.py``)."""
    seed(env.tenants[TENANT_A])

    listed = _listed(env, client)["pa_not_offered"]
    _, one = _call(
        client, "get_product", credential_headers(token=_token(env), host=HOST_A), product_id="pa_not_offered"
    )

    assert listed["offered"] is False
    assert reason in listed["not_offered_reason"]
    detail = one["structuredContent"]
    assert (detail["offered"], detail["not_offered_reason"]) == (False, listed["not_offered_reason"])


def test_get_product_carries_pricing_properties_formats_and_geography(env, client):
    from tests.factories.product import priced_product

    expires_at = datetime(2027, 3, 4, 5, 6, tzinfo=UTC)
    format_option = {"format_kind": "image", "params": {"width": 728, "height": 90}}
    priced_product(
        env.tenants[TENANT_A],
        pricing_options=[{}, {"pricing_model": "cpm", "currency": "EUR", "is_fixed": False}],
        product_id="pa_detail",
        name="Detailed",
        description="Every field set",
        delivery_type="non_guaranteed",
        format_options=[format_option],
        countries=["US", "CA"],
        channels=["display"],
        expires_at=expires_at,
        implementation_config={"ad_server_setting": AD_SERVER_SETTING},
    )

    response, result = _call(
        client, "get_product", credential_headers(token=_token(env), host=HOST_A), product_id="pa_detail"
    )

    assert response.status_code == 200
    product = result["structuredContent"]
    assert set(product) == DETAIL_FIELDS
    assert (product["name"], product["description"], product["delivery_type"]) == (
        "Detailed",
        "Every field set",
        "non_guaranteed",
    )
    pricing = {(option["currency"], option["is_fixed"]): option for option in product["pricing_options"]}
    assert set(pricing) == {("USD", True), ("EUR", False)}
    assert (pricing["USD", True]["pricing_model"], pricing["USD", True]["rate"]) == ("cpm", 5.0)
    assert (pricing["EUR", False]["rate"], pricing["EUR", False]["price_guidance"]) == (None, {"floor": 1.0})
    assert [entry["publisher_domain"] for entry in product["publisher_properties"]] == ["publisher.psatest.com"]
    assert [format_id["id"] for format_id in product["format_ids"]] == ["display_300x250_image"]
    assert product["format_options"] == [format_option]
    assert (product["countries"], product["channels"]) == (["US", "CA"], ["display"])
    assert product["is_dynamic"] is False
    assert product["expires_at"] == expires_at.isoformat()
    assert AD_SERVER_SETTING not in json.dumps(result)


def test_the_setup_status_of_a_tenant_with_nothing_set_up_is_not_ready(env, client):
    token = _token(env, tenant_id=TENANT_B)

    response, result = _call(client, "get_setup_status", credential_headers(token=token, host=HOST_B))

    assert response.status_code == 200
    status = result["structuredContent"]
    assert status["ready_for_orders"] is False
    critical = {task["key"]: task for task in status["critical"]}
    assert critical["principals_created"]["is_complete"] is False
    for task in status["critical"] + status["recommended"] + status["optional"]:
        # The task's other fields belong to the setup checklist, not to this server.
        assert {"key", "name", "is_complete"} <= set(task)
    tasks = status["critical"] + status["recommended"] + status["optional"]
    assert status["completed_count"] == sum(task["is_complete"] for task in tasks) < status["total_count"]
    assert status["progress_percent"] == int(status["completed_count"] / status["total_count"] * 100)


def test_the_setup_status_of_a_set_up_tenant_is_ready_for_orders(env, client):
    from tests.factories import (
        AdvertisingPolicyFactory,
        PrincipalFactory,
        ProductFactory,
        TenantAuthConfigFactory,
        TenantFactory,
    )

    tenant = TenantFactory(
        tenant_id="pubmcp_ready",
        virtual_host="pubmcp-ready.example.com",
        name="Ready Publisher",
        ad_server="kevel",
        auth_setup_mode=False,
        advertising_policy=AdvertisingPolicyFactory(enabled=False),
    )
    env.tenants[tenant.tenant_id] = tenant
    # TenantFactory already gives the tenant its USD currency limit.
    TenantAuthConfigFactory(tenant=tenant, oidc_enabled=True)
    PrincipalFactory(tenant=tenant)
    ProductFactory(tenant=tenant)
    token = _token(env, tenant_id=tenant.tenant_id)

    response, result = _call(client, "get_setup_status", credential_headers(token=token, host=tenant.virtual_host))

    assert response.status_code == 200
    status = result["structuredContent"]
    assert status["ready_for_orders"] is True, status["critical"]
    assert all(task["is_complete"] for task in status["critical"])


# --- the token's life, from the Users page to the MCP server ------------------------------------

JOURNEY_MANAGER = "manager@pubmcp-a.example"
JOURNEY_ADMIN = "admin@pubmcp-a.example"


def _users_page_client(test_admin_app, email: str) -> Any:
    users_client = tenant_user_client(test_admin_app, email, auth_method="oidc")
    with users_client.session_transaction() as flask_session:
        flask_session["tenant_id"] = TENANT_A
    return users_client


def test_a_token_from_the_users_page_works_until_rotated_revoked_demoted_or_deactivated(env, client, test_admin_app):
    from tests.factories import UserFactory

    manager = UserFactory(tenant=env.tenants[TENANT_A], email=JOURNEY_MANAGER, role="manager")
    UserFactory(tenant=env.tenants[TENANT_A], email=JOURNEY_ADMIN, role="admin")
    as_manager = _users_page_client(test_admin_app, JOURNEY_MANAGER)
    as_admin = _users_page_client(test_admin_app, JOURNEY_ADMIN)
    token_url = f"/tenant/{TENANT_A}/users/publisher-token"
    manager_url = f"/tenant/{TENANT_A}/users/{manager.user_id}"

    def issue() -> str:
        response = as_manager.post(token_url)
        assert response.status_code == 200
        return response.get_json()["token"]

    def assert_served(token: str) -> None:
        response, result = _call(client, "get_setup_status", credential_headers(token=token, host=HOST_A))
        assert response.status_code == 200
        assert result.get("isError") is not True, result

    def assert_refused(token: str) -> None:
        response, result = _call(client, "get_setup_status", credential_headers(token=token, host=HOST_A))
        _assert_refused(response, result, "AUTH_INVALID")

    first = issue()
    assert_served(first)

    second = issue()
    assert_refused(first)
    assert_served(second)

    assert as_manager.delete(token_url).get_json() == {"success": True, "revoked": True}
    assert_refused(second)

    third = issue()
    assert_served(third)
    assert as_admin.post(f"{manager_url}/update_role", data={"role": "viewer"}).status_code == 302
    assert_refused(third)

    assert as_admin.post(f"{manager_url}/update_role", data={"role": "manager"}).status_code == 302
    # A manager again, and still refused: the demotion deleted the token, it did not only suspend it.
    assert_refused(third)
    fourth = issue()
    assert_served(fourth)
    assert as_admin.post(f"{manager_url}/toggle").status_code == 302
    assert_refused(fourth)
    # Active again, and still refused: the deactivation deleted the token too.
    assert as_admin.post(f"{manager_url}/toggle").status_code == 302
    assert_refused(fourth)


# --- which tenant the Host names -----------------------------------------------------------------


@pytest.mark.parametrize(
    "host", [f"{HOST_A}:8443", HOST_A.upper(), "PubMcp-A.Example.COM:443"], ids=["port", "upper-case", "mixed-and-port"]
)
def test_the_host_names_the_tenant_whatever_its_port_or_letter_case(env, client, host):
    _seed_products(env)

    response, result = _call(client, "list_products", credential_headers(token=_token(env), host=host))

    assert response.status_code == 200
    listed = {product["product_id"] for product in result["structuredContent"]["products"]}
    assert listed == {"pa_offered", "pa_unauthorized", "pa_archived"}


def test_a_forwarded_host_does_not_name_the_tenant(env, client):
    """Only the ``Host`` is read; a proxy that has to rewrite it does so before the app (``_detect_tenant``)."""
    headers = {**credential_headers(token=_token(env), host="nobody.example.com"), "X-Forwarded-Host": HOST_A}

    response, result = _call(client, "list_products", headers)

    assert response.status_code == 200
    assert_envelope_shape(_envelope(result), "TENANT_UNDEFINED", recovery="terminal")
