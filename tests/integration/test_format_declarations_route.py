"""GET /api/tenant/<tenant_id>/inventory/format-declarations drafts format_options from synced GAM sizes.

The route reads the selected ad units (placements resolve to their ad units) through the
tenant-scoped repository and the tenant's creative agent catalogue. Under the test settings
the registry serves the checked-in reference catalogue, so no network is dialled; the two
tests of an unreachable agent replace the registry, the one system here we do not own.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.admin.blueprints.products import _parse_authored_format_options
from src.core.creative_agent_registry import FormatFetchResult
from src.core.format_cache import load_reference_formats
from tests.factories import GAMInventoryFactory, ProductFactory, TenantFactory, UserFactory
from tests.integration.gam_oauth_helpers import log_in

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

REFERENCE_AGENT = str(
    next(f for f in load_reference_formats() if f.format_id.id == "display_image").format_id.agent_url
)


@pytest.fixture
def own_tenant(bound_factory_session):
    return TenantFactory()


@pytest.fixture
def other_tenant(bound_factory_session):
    return TenantFactory()


@pytest.fixture
def member_client(admin_client, own_tenant, gam_oauth_configured):
    """The admin client logged in as a member of ``own_tenant`` and of nothing else."""
    log_in(admin_client, UserFactory(tenant=own_tenant, role="admin"))
    return admin_client


def _ad_unit(tenant, inventory_id: str, *sizes: dict, name: str | None = None) -> None:
    GAMInventoryFactory(
        tenant=tenant,
        inventory_id=inventory_id,
        inventory_metadata={"sizes": list(sizes)},
        **({"name": name} if name else {}),
    )


def _placement(tenant, inventory_id: str, ad_unit_ids: list[str], name: str | None = None) -> None:
    GAMInventoryFactory(
        tenant=tenant,
        inventory_type="placement",
        inventory_id=inventory_id,
        inventory_metadata={"ad_unit_ids": ad_unit_ids},
        **({"name": name} if name else {}),
    )


def _draft(client, tenant_id: str, ids: str):
    return client.get(f"/api/tenant/{tenant_id}/inventory/format-declarations?ids={ids}")


def _browser(width: int, height: int) -> dict:
    return {"width": width, "height": height, "environment_type": "BROWSER", "is_aspect_ratio": False}


def test_selected_ad_units_and_placements_give_declarations_the_form_accepts(member_client, own_tenant):
    _ad_unit(own_tenant, "au_mrec", _browser(300, 250), _browser(1, 1))
    _ad_unit(own_tenant, "au_leader", {"width": 728, "height": 90})  # synced before the environment was stored
    _placement(own_tenant, "pl_top", ["au_leader"])

    response = _draft(member_client, own_tenant.tenant_id, "au_mrec,pl_top")

    assert response.status_code == 200
    body = response.get_json()
    assert body["format_options"] == [
        {
            "format_kind": "image",
            "params": {"width": 300, "height": 250},
            "v1_format_ref": [{"agent_url": REFERENCE_AGENT, "id": "display_image", "width": 300, "height": 250}],
        },
        {
            "format_kind": "image",
            "params": {"width": 728, "height": 90},
            "v1_format_ref": [{"agent_url": REFERENCE_AGENT, "id": "display_image", "width": 728, "height": 90}],
        },
    ]
    assert _parse_authored_format_options(body["text"]) == body["format_options"]
    assert [skipped["size"] for skipped in body["skipped"]] == ["1x1"]
    assert any("728x90" in warning for warning in body["warnings"])


def test_the_selection_suggests_the_products_name_description_channels_and_measurement(
    member_client, own_tenant, bound_factory_session
):
    """Only the selected rows name the product; a placement's ad units give sizes, not names."""
    own_tenant.measurement_providers = {"providers": ["Publisher Ad Server"], "default": "Publisher Ad Server"}
    bound_factory_session.commit()
    _ad_unit(own_tenant, "au_mrec", _browser(300, 250), name="Homepage Top")
    _ad_unit(own_tenant, "au_leader", _browser(728, 90), name="Leaderboard")
    _placement(own_tenant, "pl_sports", ["au_leader"], name="Sports")

    response = _draft(member_client, own_tenant.tenant_id, "au_mrec,pl_sports")

    assert response.status_code == 200
    assert response.get_json()["suggestions"] == {
        "name": "Homepage Top, Sports",
        "description": "Banner ads in 1 ad unit and 1 placement, at 300x250 and 728x90.",
        "channels": ["display"],
        "delivery_measurement_provider": "Publisher Ad Server",
    }


def test_a_video_only_selection_is_named_without_formats_or_channels(member_client, own_tenant):
    video = {"width": 640, "height": 480, "environment_type": "VIDEO_PLAYER", "is_aspect_ratio": False}
    _ad_unit(own_tenant, "au_preroll", video, name="Pre-roll")

    body = _draft(member_client, own_tenant.tenant_id, "au_preroll").get_json()

    assert (body["format_options"], body["text"]) == ([], "")
    assert body["suggestions"] == {
        "name": "Pre-roll",
        "description": "Ads in the ad unit Pre-roll.",
        "channels": [],
        "delivery_measurement_provider": None,
    }


def test_another_tenants_inventory_is_never_read(member_client, own_tenant, other_tenant):
    """The placement names an ad unit id that exists only in the other tenant."""
    _ad_unit(own_tenant, "au_own", _browser(300, 250))
    _ad_unit(other_tenant, "au_foreign", _browser(970, 250))
    _placement(own_tenant, "pl_mixed", ["au_own", "au_foreign"])

    own = _draft(member_client, own_tenant.tenant_id, "pl_mixed,au_foreign")

    assert own.status_code == 200
    assert [d["params"] for d in own.get_json()["format_options"]] == [{"width": 300, "height": 250}]


def test_a_member_of_another_tenant_is_refused(member_client, other_tenant):
    _ad_unit(other_tenant, "au_foreign", _browser(970, 250))

    response = _draft(member_client, other_tenant.tenant_id, "au_foreign")

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("ids", "status", "message_part"),
    [
        ("", 400, "Select ad units or placements"),
        ("au_unknown", 422, "not in the synced inventory"),
        ("au_sizeless", 422, "no synced sizes"),
    ],
)
def test_no_sizes_says_why(member_client, own_tenant, ids, status, message_part):
    _ad_unit(own_tenant, "au_sizeless")

    response = _draft(member_client, own_tenant.tenant_id, ids)

    assert response.status_code == status
    assert message_part in response.get_json()["error"]


@pytest.mark.parametrize(
    "registry_answer",
    [
        AsyncMock(side_effect=TimeoutError()),
        AsyncMock(return_value=FormatFetchResult(formats=[], errors=[MagicMock()], failed_agent_urls=["agent"])),
    ],
    ids=["timeout", "agent unreachable"],
)
def test_an_unreachable_creative_agent_still_drafts_without_references(member_client, own_tenant, registry_answer):
    _ad_unit(own_tenant, "au_mrec", _browser(300, 250))
    registry = MagicMock(list_all_formats_with_errors=registry_answer)

    with patch("src.services.format_declarations.get_creative_agent_registry", return_value=registry):
        response = _draft(member_client, own_tenant.tenant_id, "au_mrec")

    assert response.status_code == 200
    body = response.get_json()
    assert body["format_options"] == [{"format_kind": "image", "params": {"width": 300, "height": 250}}]
    assert any("could not be read" in warning for warning in body["warnings"])


@pytest.mark.parametrize("ad_server", ["google_ad_manager", "mock"])
def test_the_button_is_on_the_gam_product_forms_only(authenticated_admin_session, bound_factory_session, ad_server):
    tenant = TenantFactory(ad_server=ad_server)
    product = ProductFactory(tenant=tenant)
    pages = [
        authenticated_admin_session.get(f"/tenant/{tenant.tenant_id}/products/add"),
        authenticated_admin_session.get(f"/tenant/{tenant.tenant_id}/products/{product.product_id}/edit"),
    ]

    assert [page.status_code for page in pages] == [200, 200]
    expected = ad_server == "google_ad_manager"
    for page in pages:
        html = page.get_data(as_text=True)
        assert ('id="generate-formats-btn"' in html) is expected
        assert ("Fill the form from the selected ad units and placements" in html) is expected
        # the form fills itself when a selection is applied in the inventory picker
        assert ("window.inventoryPicker.setOnApplyCallback(" in html) is expected
        assert (f"/api/tenant/{tenant.tenant_id}/inventory/format-declarations" in html) is expected
