"""The publisher MCP server at /publisher/mcp: read-only tools for a tenant's admin-UI users.

Driven over HTTP through the real app, so the mount, the token resolver, the 401 lift
(``AuthChallengeResponder``) and the audit record are all on the path. BDD does not reach this
server: it is not an AdCP agent, and its caller is a publisher user rather than a buyer.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.core.credentials import hash_token, mint_publisher_token, mint_token
from src.core.database.models import AuditLog, PublisherToken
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
        headers={**headers, "Accept": "application/json, text/event-stream"},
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
