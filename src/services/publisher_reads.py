"""The reads the publisher MCP server answers: a tenant's setup status and its products.

Read-only. Each function takes the tenant the caller was resolved in and returns a plain dict,
the shape the publisher MCP tool returns. A product is described by what the admin products
page shows of it; its ``implementation_config`` (ad-server settings) is never part of it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from src.core.database.product_pricing import get_product_pricing_options
from src.core.database.repositories.product import ProductOfferStatus
from src.core.database.repositories.uow import ProductUoW
from src.core.errors.details import ProductRefDetails
from src.core.exceptions import AdCPProductNotFoundError
from src.services.setup_checklist_service import SetupChecklistService


def setup_status(tenant_id: str) -> dict[str, Any]:
    """The tenant's setup checklist: progress, readiness for orders, and each task's state."""
    return SetupChecklistService(tenant_id).get_setup_status()


def list_products(tenant_id: str) -> dict[str, Any]:
    """Every product of the tenant, archived ones included, each with whether buyers are offered it."""
    with ProductUoW(tenant_id) as uow:
        return {"products": [_product_summary(status) for status in uow.list_with_offer_status()]}


def get_product(tenant_id: str, product_id: str) -> dict[str, Any]:
    """One product of the tenant in detail. PRODUCT_NOT_FOUND when the tenant has no product *product_id*."""
    with ProductUoW(tenant_id) as uow:
        statuses = uow.list_with_offer_status([product_id])
        if not statuses:
            raise AdCPProductNotFoundError(details=ProductRefDetails(product_id=product_id), field="product_id")
        status = statuses[0]
        product = status.product
        return {
            **_product_summary(status),
            "pricing_options": get_product_pricing_options(product),
            "publisher_properties": status.publisher_properties,
            "format_ids": product.format_ids or [],
            "format_options": product.format_options or [],
            "countries": product.countries or [],
            "channels": product.channels or [],
            "is_dynamic": product.is_dynamic,
            "expires_at": _iso(product.expires_at),
        }


def _product_summary(status: ProductOfferStatus) -> dict[str, Any]:
    product = status.product
    return {
        "product_id": product.product_id,
        "name": product.name,
        "description": product.description,
        "delivery_type": product.delivery_type,
        "archived_at": _iso(product.archived_at),
        "offered": status.not_offered_reason is None,
        "not_offered_reason": status.not_offered_reason,
    }


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None
