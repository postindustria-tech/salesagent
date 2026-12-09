"""A signed-in admin sees which build is running; a visitor who is not signed in does not."""

import pytest

from tests.factories import TenantFactory
from tests.helpers.admin_session import admin_auth_session, admin_test_app

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


@pytest.mark.parametrize("oidc_sign_in", [True, False], ids=["oidc", "google"])
def test_the_admin_pages_show_the_version_and_commit_to_a_signed_in_admin(factory_session, monkeypatch, oidc_sign_in):
    """Both sign-in paths set ``user`` in the session; only the OIDC one sets ``authenticated``."""
    monkeypatch.setattr("src.admin.app.get_build_commit", lambda: "a19aa5250")
    monkeypatch.setattr("src.admin.app.get_version", lambda: "9.9.9")
    tenant = TenantFactory(ad_server="mock")
    factory_session.commit()
    app = admin_test_app()

    with app.test_client() as client:
        signed_out = client.get("/login").get_data(as_text=True)
        admin_auth_session(client, tenant.tenant_id)
        if not oidc_sign_in:
            with client.session_transaction() as flask_session:
                del flask_session["authenticated"]
        signed_in = client.get(f"/tenant/{tenant.tenant_id}/products/add").get_data(as_text=True)

    assert "Sales Agent version 9.9.9, commit a19aa5250" in signed_in
    assert "a19aa5250" not in signed_out
