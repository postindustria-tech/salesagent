"""The 'Delivery Measurement Provider' field is a text field with suggestions.

Its hint promised a selection and the browser drew a dropdown arrow on it, but on a filled
field the arrow opened no list: a datalist shows only the options that match the value.
"""

import pytest

from tests.factories import ProductFactory, TenantFactory
from tests.helpers.admin_session import admin_auth_session, admin_test_app

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


HINT = "Matching providers are suggested as you type; clear the field to see them all."


def _page(tenant_id: str, path: str) -> str:
    with admin_test_app().test_client() as client:
        admin_auth_session(client, tenant_id)
        response = client.get(f"/tenant/{tenant_id}/products/{path}")
    assert response.status_code == 200, response.data[:2000]
    return response.get_data(as_text=True)


@pytest.mark.parametrize("ad_server", ["mock", "google_ad_manager"])
@pytest.mark.parametrize("path", ["add", "existing/edit"])
def test_the_product_form_does_not_present_the_provider_field_as_a_dropdown(factory_session, ad_server, path):
    tenant = TenantFactory(ad_server=ad_server)
    ProductFactory(tenant=tenant, product_id="existing")
    factory_session.commit()

    page = _page(tenant.tenant_id, path)

    assert 'name="delivery_measurement_provider"' in page
    assert HINT in page
    assert "Select from configured providers" not in page
    assert "input[list]::-webkit-calendar-picker-indicator" in page
