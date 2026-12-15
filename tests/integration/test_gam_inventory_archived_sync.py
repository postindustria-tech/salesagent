"""An incremental GAM sync records what GAM archived, without importing archived inventory it never had.

The incremental query asks GAM for every ad unit and placement modified since the last sync,
archived ones included (``inventory_statement``). ``GAMInventoryService._write_inventory_batch``
then updates the rows the tenant already has, so a unit archived in GAM stops being offered as
active, and skips archived items that were never synced, so a network with thousands of
archived units does not import them all.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.adapters.gam_inventory_discovery import AdUnit, AdUnitStatus, Placement
from src.services.gam_inventory_service import GAMInventoryService
from tests.factories import GAMInventoryFactory, TenantFactory
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_SIZES = [{"width": 300, "height": 250, "environment_type": "BROWSER", "is_aspect_ratio": False}]


def _ad_unit(unit_id: str, status: AdUnitStatus) -> AdUnit:
    return AdUnit(
        id=unit_id,
        name=f"unit {unit_id}",
        ad_unit_code=f"code_{unit_id}",
        parent_id=None,
        status=status,
        description=None,
        target_window=None,
        effective_applied_labels=[],
        explicitly_targeted=False,
        has_children=False,
        path=[f"unit {unit_id}"],
        sizes=_SIZES,
    )


def _placement(placement_id: str, status: str) -> Placement:
    return Placement(
        id=placement_id,
        name=f"placement {placement_id}",
        description=None,
        placement_code=f"code_{placement_id}",
        status=status,
        is_ad_sense_targeting_enabled=False,
        ad_unit_ids=[],
        targeting_description=None,
    )


def _stored(service: GAMInventoryService, tenant_id: str, inventory_type: str) -> dict[str, dict]:
    return {row["id"]: row for row in service.search_inventory(tenant_id, inventory_type=inventory_type)}


def test_an_ad_unit_archived_in_gam_is_no_longer_active(integration_db):
    with IntegrationEnv() as env:
        tenant = TenantFactory(tenant_id="t-archived-units", subdomain="t-archived-units")
        GAMInventoryFactory(tenant=tenant, inventory_id="au_known", status="ACTIVE")
        env._commit_factory_data()
        service = GAMInventoryService(env._session)

        service._write_inventory_batch(
            tenant.tenant_id,
            "ad_unit",
            [
                _ad_unit("au_known", AdUnitStatus.ARCHIVED),
                _ad_unit("au_never_synced", AdUnitStatus.ARCHIVED),
                _ad_unit("au_new", AdUnitStatus.INACTIVE),
            ],
            datetime.now(UTC),
        )

        stored = _stored(service, tenant.tenant_id, "ad_unit")

    assert {unit_id: row["status"] for unit_id, row in stored.items()} == {
        "au_known": "ARCHIVED",
        "au_new": "INACTIVE",
    }
    assert stored["au_new"]["metadata"]["sizes"] == _SIZES


def test_a_placement_archived_in_gam_is_no_longer_active(integration_db):
    with IntegrationEnv() as env:
        tenant = TenantFactory(tenant_id="t-archived-placements", subdomain="t-archived-placements")
        GAMInventoryFactory(
            tenant=tenant, inventory_type="placement", inventory_id="pl_known", status="ACTIVE", inventory_metadata={}
        )
        env._commit_factory_data()
        service = GAMInventoryService(env._session)

        service._write_inventory_batch(
            tenant.tenant_id,
            "placement",
            [_placement("pl_known", "ARCHIVED"), _placement("pl_never_synced", "ARCHIVED")],
            datetime.now(UTC),
        )

        stored = _stored(service, tenant.tenant_id, "placement")

    assert {placement_id: row["status"] for placement_id, row in stored.items()} == {"pl_known": "ARCHIVED"}
