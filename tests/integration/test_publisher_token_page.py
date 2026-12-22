"""A tenant manager or admin creates, rotates and revokes their own publisher MCP token on the Users page.

The token is personal: the response carries the plaintext once, and
the table keeps only its hash.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from src.core.credentials import hash_token
from src.core.database.models import PublisherToken
from tests.helpers.admin_session import tenant_user_client

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

TENANT_ID = "pubtok_tenant"
MANAGER = "manager@pubtok.example"
VIEWER = "viewer@pubtok.example"
OTHER = "other@pubtok.example"
URL = f"/tenant/{TENANT_ID}/users/publisher-token"


@pytest.fixture
def token_tenant(integration_db):
    from tests.factories import TenantFactory, UserFactory
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv(tenant_id=TENANT_ID) as env:
        tenant = TenantFactory(tenant_id=TENANT_ID, name="Tokens", subdomain="pubtok")
        UserFactory(tenant=tenant, user_id="pubtok_manager", email=MANAGER, role="manager")
        UserFactory(tenant=tenant, user_id="pubtok_viewer", email=VIEWER, role="viewer")
        UserFactory(tenant=tenant, user_id="pubtok_other", email=OTHER, role="admin")
        yield env


def _client(app, email):
    client = tenant_user_client(app, email, auth_method="oidc")
    with client.session_transaction() as sess:
        sess["tenant_id"] = TENANT_ID
    return client


def _rows(env):
    env.get_session().expire_all()
    rows = env.get_session().scalars(select(PublisherToken).filter_by(tenant_id=TENANT_ID))
    return {row.user_id: row for row in rows}


def test_a_manager_creates_a_token_and_only_its_hash_is_stored(token_tenant, test_admin_app):
    response = _client(test_admin_app, MANAGER).post(URL)

    assert response.status_code == 200
    token = response.get_json()["token"]
    assert token.startswith("pub_")
    row = _rows(token_tenant)["pubtok_manager"]
    assert row.token_hash == hash_token(token)
    assert row.token_prefix == token[:12]
    assert row.expires_at - row.created_at == PublisherToken.LIFETIME


def test_creating_again_rotates_the_same_row(token_tenant, test_admin_app):
    client = _client(test_admin_app, MANAGER)
    first = client.post(URL).get_json()["token"]
    second = client.post(URL).get_json()["token"]

    rows = _rows(token_tenant)
    assert first != second
    assert list(rows) == ["pubtok_manager"]
    assert rows["pubtok_manager"].token_hash == hash_token(second)


def test_revoking_deletes_only_the_callers_token(token_tenant, test_admin_app):
    _client(test_admin_app, MANAGER).post(URL)
    _client(test_admin_app, OTHER).post(URL)

    response = _client(test_admin_app, MANAGER).delete(URL)

    assert response.get_json() == {"success": True, "revoked": True}
    assert list(_rows(token_tenant)) == ["pubtok_other"]


def test_the_page_shows_the_prefix_and_never_the_token(token_tenant, test_admin_app):
    client = _client(test_admin_app, MANAGER)
    token = client.post(URL).get_json()["token"]

    page = client.get(f"/tenant/{TENANT_ID}/users").get_data(as_text=True)

    assert "Your Publisher MCP Access Token" in page
    assert token[:12] in page
    assert token not in page


def test_a_viewer_is_refused_and_told_why_on_the_page(token_tenant, test_admin_app):
    client = _client(test_admin_app, VIEWER)

    assert client.post(URL).status_code == 403
    assert _rows(token_tenant) == {}
    assert "Your role is read-only" in client.get(f"/tenant/{TENANT_ID}/users").get_data(as_text=True)


def test_the_token_response_is_never_stored_by_a_cache(token_tenant, test_admin_app):
    response = _client(test_admin_app, MANAGER).post(URL)

    assert response.headers["Cache-Control"] == "no-store"


def test_revoking_without_a_token_changes_nothing(token_tenant, test_admin_app):
    response = _client(test_admin_app, MANAGER).delete(URL)

    assert response.get_json() == {"success": True, "revoked": False}


def test_a_demotion_to_viewer_deletes_the_users_token(token_tenant, test_admin_app):
    _client(test_admin_app, MANAGER).post(URL)

    response = _client(test_admin_app, OTHER).post(
        f"/tenant/{TENANT_ID}/users/pubtok_manager/update_role", data={"role": "viewer"}
    )

    assert response.status_code == 302
    assert "pubtok_manager" not in _rows(token_tenant)


def test_a_role_change_that_may_still_write_keeps_the_token(token_tenant, test_admin_app):
    _client(test_admin_app, MANAGER).post(URL)

    _client(test_admin_app, OTHER).post(f"/tenant/{TENANT_ID}/users/pubtok_manager/update_role", data={"role": "admin"})

    assert "pubtok_manager" in _rows(token_tenant)


def test_deactivating_a_user_deletes_their_token(token_tenant, test_admin_app):
    _client(test_admin_app, MANAGER).post(URL)

    response = _client(test_admin_app, OTHER).post(f"/tenant/{TENANT_ID}/users/pubtok_manager/toggle")

    assert response.status_code == 302
    assert "pubtok_manager" not in _rows(token_tenant)


def test_the_page_offers_the_mcp_config_with_the_tenants_own_address(token_tenant, test_admin_app):
    """The address is the tenant's stored origin, not the origin of the admin request (http here).

    The JSON itself is built in the browser, so this checks what the server gives it.
    """
    from src.core.database.models import Tenant

    client = _client(test_admin_app, MANAGER)
    client.post(URL)
    tenant = token_tenant.get_session().scalars(select(Tenant).filter_by(tenant_id=TENANT_ID)).one()

    page = client.get(f"/tenant/{TENANT_ID}/users").get_data(as_text=True)

    assert tenant.agent_url.startswith("https://")
    assert f'"{tenant.agent_url}/publisher/mcp"' in page
    # One button beside the token, one in the window that shows a new token.
    assert page.count(">Copy MCP config</button>") == 2


def test_the_page_offers_no_mcp_config_without_a_token_or_to_a_viewer(token_tenant, test_admin_app):
    users_page = f"/tenant/{TENANT_ID}/users"

    without_token = _client(test_admin_app, MANAGER).get(users_page).get_data(as_text=True)
    as_viewer = _client(test_admin_app, VIEWER).get(users_page).get_data(as_text=True)

    # Without a token only the window for a new one carries the button.
    assert without_token.count(">Copy MCP config</button>") == 1
    assert ">Copy MCP config</button>" not in as_viewer
