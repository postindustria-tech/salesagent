"""GAM inventory repository — tenant-scoped reads of the synced ad units and placements."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.database.models import GAMInventory


class GAMInventoryRepository:
    """Tenant-scoped read access to synced GAM inventory.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def with_placement_ad_units(self, inventory_ids: Collection[str]) -> list[GAMInventory]:
        """The rows *inventory_ids* name, plus the synced ad units their placements target.

        A placement carries no sizes, only ``ad_unit_ids``; its ad units carry them. Each
        row appears once. An id the tenant has not synced is absent.
        """
        rows = list(
            self._session.scalars(
                select(GAMInventory).where(
                    GAMInventory.tenant_id == self._tenant_id, GAMInventory.inventory_id.in_(list(inventory_ids))
                )
            )
        )
        placement_ad_unit_ids = {
            ad_unit_id
            for row in rows
            if row.inventory_type == "placement"
            for ad_unit_id in (row.inventory_metadata or {}).get("ad_unit_ids", [])
        } - {row.inventory_id for row in rows if row.inventory_type == "ad_unit"}
        if placement_ad_unit_ids:
            rows.extend(
                self._session.scalars(
                    select(GAMInventory).where(
                        GAMInventory.tenant_id == self._tenant_id,
                        GAMInventory.inventory_type == "ad_unit",
                        GAMInventory.inventory_id.in_(list(placement_ad_unit_ids)),
                    )
                )
            )
        return rows
