"""The GAM product edit form can remove inventory targeting as well as add it.

The form always submits ``targeted_ad_unit_ids`` and ``targeted_placement_ids``. A field
submitted empty means the seller removed the last entry. The handler used to read an
empty field as "nothing to change", so the last placement or ad unit of a product could
not be removed (seen 2026-12-09).
"""

import pytest
from sqlalchemy import select

from src.core.database.models import Product, ProductInventoryMapping
from tests.factories import ProductFactory, TenantFactory
from tests.factories.core import seed_property_tag_selection
from tests.helpers.admin_product_form import minimal_product_edit_form
from tests.helpers.admin_session import admin_auth_session, admin_test_app

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

STORED_TARGETING = {"targeted_ad_unit_ids": ["111", "112"], "targeted_placement_ids": ["222"]}


@pytest.fixture
def gam_product(factory_session):
    """A GAM tenant's product that targets two ad units and one placement."""
    tenant = TenantFactory(ad_server="google_ad_manager")
    seed_property_tag_selection(tenant)
    ProductFactory(tenant=tenant, product_id="targeted", implementation_config=dict(STORED_TARGETING))
    factory_session.commit()
    return tenant.tenant_id


def _saved(response) -> bool:
    """A saved edit redirects to the product list; a refused one goes back to the edit page."""
    return response.status_code == 302 and not response.headers["Location"].endswith("/edit")


def _edit(tenant_id: str, **fields: str):
    with admin_test_app().test_client() as client:
        admin_auth_session(client, tenant_id)
        return client.post(
            f"/tenant/{tenant_id}/products/targeted/edit",
            data=minimal_product_edit_form(**fields),
        )


def _stored_targeting(session, tenant_id: str) -> dict[str, list[str] | None]:
    session.expire_all()
    product = session.scalars(select(Product).filter_by(tenant_id=tenant_id, product_id="targeted")).one()
    return {key: product.implementation_config.get(key) for key in STORED_TARGETING}


def _mapped_inventory(session, tenant_id: str) -> set[tuple[str, str]]:
    session.expire_all()
    rows = session.scalars(select(ProductInventoryMapping).filter_by(tenant_id=tenant_id, product_id="targeted"))
    return {(row.inventory_type, row.inventory_id) for row in rows}


def test_an_empty_placement_field_removes_the_last_placement(gam_product, factory_session):
    response = _edit(gam_product, targeted_ad_unit_ids="111,112", targeted_placement_ids="")

    assert _saved(response), response.headers.get("Location")
    assert _stored_targeting(factory_session, gam_product) == {
        "targeted_ad_unit_ids": ["111", "112"],
        "targeted_placement_ids": None,
    }
    assert _mapped_inventory(factory_session, gam_product) == {("ad_unit", "111"), ("ad_unit", "112")}


def test_an_empty_ad_unit_field_removes_the_last_ad_unit(gam_product, factory_session):
    response = _edit(gam_product, targeted_ad_unit_ids="", targeted_placement_ids="222")

    assert _saved(response), response.headers.get("Location")
    assert _stored_targeting(factory_session, gam_product) == {
        "targeted_ad_unit_ids": None,
        "targeted_placement_ids": ["222"],
    }
    assert _mapped_inventory(factory_session, gam_product) == {("placement", "222")}


def test_a_field_that_is_not_submitted_keeps_what_is_stored(gam_product, factory_session):
    response = _edit(gam_product)

    assert _saved(response), response.headers.get("Location")
    assert _stored_targeting(factory_session, gam_product) == STORED_TARGETING


def test_both_fields_empty_remove_all_inventory(gam_product, factory_session):
    response = _edit(gam_product, targeted_ad_unit_ids="", targeted_placement_ids="")

    assert _saved(response), response.headers.get("Location")
    assert _stored_targeting(factory_session, gam_product) == {
        "targeted_ad_unit_ids": None,
        "targeted_placement_ids": None,
    }
    assert _mapped_inventory(factory_session, gam_product) == set()


@pytest.mark.parametrize(
    "fields",
    [
        {"targeted_ad_unit_ids": "111,homepage_top", "targeted_placement_ids": ""},
        {"targeted_ad_unit_ids": "", "targeted_placement_ids": "sports_placement"},
    ],
)
def test_an_id_that_is_not_numeric_is_refused_and_nothing_changes(gam_product, factory_session, fields):
    response = _edit(gam_product, **fields)

    assert not _saved(response)
    assert _stored_targeting(factory_session, gam_product) == STORED_TARGETING


def test_the_edit_page_renders_the_stored_ids_into_the_form_fields(gam_product):
    """The save reads these fields, so the page must not depend on a script to fill them."""
    with admin_test_app().test_client() as client:
        admin_auth_session(client, gam_product)
        page = client.get(f"/tenant/{gam_product}/products/targeted/edit").get_data(as_text=True)

    assert 'name="targeted_ad_unit_ids" style="display: none;">111,112</textarea>' in page
    assert 'name="targeted_placement_ids" style="display: none;">222</textarea>' in page
