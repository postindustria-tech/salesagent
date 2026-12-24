"""The reads the publisher MCP server answers: setup status, products, media buys, approvals and delivery.

Read-only. Each function takes the tenant the caller was resolved in and returns a plain dict,
the shape the publisher MCP tool returns. Every dict is built field by field from an explicit
list, so nothing reaches the answer by being added to a row: a product's
``implementation_config``, a principal's ad server mappings and token, a buy's stored request
(webhook addresses and credentials) and a package's ad server line item stay out.

Text a buyer wrote (a buy's name and PO number, a package's targeting, a creative's name) is
returned inside a ``buyer_supplied`` object, never beside the seller's own fields, so an
assistant reading the answer can treat it as data.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, datetime, timedelta
from typing import Any, cast

from src.core.database.models import (
    Creative,
    CreativeAssignment,
    MediaBuy,
    MediaPackage,
    PersistedMediaBuyStatus,
    WorkflowStep,
)
from src.core.database.product_pricing import get_product_pricing_options
from src.core.database.repositories.product import ProductOfferStatus
from src.core.database.repositories.uow import MediaBuyUoW, ProductUoW, TenantConfigUoW
from src.core.errors.details import EntityRefDetails, ProductRefDetails
from src.core.exceptions import AdCPMediaBuyNotFoundError, AdCPProductNotFoundError, AdCPValidationError
from src.core.helpers import enum_value
from src.core.resolved_identity import PublisherIdentity, identity_of
from src.core.schemas import GetMediaBuyDeliveryRequest
from src.core.tools.media_buy_delivery import get_media_buy_delivery
from src.services.setup_checklist_service import SetupChecklistService

#: The most a list tool returns in one page; its schema refuses a larger ``limit``.
MAX_PAGE = 200
#: The page size when the caller names none.
DEFAULT_PAGE = 50
#: The newest workflow steps ``get_media_buy`` reports for one buy.
MAX_BUY_STEPS = 50
#: The seller's own pricing terms stored with a package; ``platform_line_item_id`` and the rest stay out.
_PACKAGE_PRICING_KEYS = ("pricing_model", "rate", "currency", "is_fixed", "bid_price")
#: The longest delivery window ``get_delivery_report`` reads, end day excluded: a leap year.
MAX_DELIVERY_DAYS = 366
#: What a workflow step is about, by the tool that opened it.
_KIND_OF_TOOL = {"create_media_buy": "media_buy", "update_media_buy": "media_buy_update", "sync_creatives": "creative"}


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


def _iso(moment: datetime | date | None) -> str | None:
    return moment.isoformat() if moment else None


def whoami(identity: PublisherIdentity) -> dict[str, Any]:
    """The caller: its tenant, its user and role, and its token's prefix and dates (never the token)."""
    with TenantConfigUoW(identity.tenant_id) as uow:
        assert uow.tenant_config is not None
        token = uow.tenant_config.get_publisher_token(identity.user_id)
        # None only when the token was revoked between the resolver's lookup and this one.
        token_answer = (
            {
                "prefix": token.token_prefix,
                "created_at": _iso(token.created_at),
                "expires_at": _iso(token.expires_at),
                "last_used_at": _iso(token.last_used_at),
            }
            if token
            else None
        )
    return {
        "tenant": {"tenant_id": identity.tenant_id, "name": identity.tenant.name},
        "user": {"user_id": identity.user_id, "email": identity.email, "role": identity.role},
        "token": token_answer,
    }


def list_media_buys(
    tenant_id: str,
    *,
    statuses: Collection[PersistedMediaBuyStatus] | None,
    start_date_from: date | None,
    start_date_to: date | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    """One page of the tenant's media buys, newest first, with the total the filters match.

    A start window that ends before it begins is refused, as an empty delivery window is.
    """
    if start_date_from is not None and start_date_to is not None and start_date_from > start_date_to:
        raise AdCPValidationError(field="start_date_from")
    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None and uow.workflows is not None
        buys, total = uow.media_buys.page_for_tenant(
            statuses=statuses,
            start_date_from=start_date_from,
            start_date_to=start_date_to,
            offset=offset,
            limit=limit,
        )
        awaiting = uow.workflows.media_buy_ids_awaiting_approval([buy.media_buy_id for buy in buys])
        summaries = [_buy_summary(buy, buy.media_buy_id in awaiting) for buy in buys]
    return _page("media_buys", summaries, total, offset, limit)


def get_media_buy(tenant_id: str, media_buy_id: str) -> dict[str, Any]:
    """One media buy of the tenant in full. MEDIA_BUY_NOT_FOUND for a buy the tenant does not hold."""
    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None and uow.workflows is not None
        assert uow.creatives is not None and uow.assignments is not None
        buy = _buy_or_not_found(uow, media_buy_id)
        assignments = uow.assignments.get_by_media_buy(media_buy_id)
        creatives = {
            (creative.creative_id, creative.principal_id): creative
            for creative in uow.creatives.admin_get_by_ids([assignment.creative_id for assignment in assignments])
        }
        steps = uow.workflows.list_by_tenant(object_type="media_buy", object_id=media_buy_id, limit=MAX_BUY_STEPS)
        awaiting = bool(uow.workflows.media_buy_ids_awaiting_approval([media_buy_id]))
        return {
            **_buy_summary(buy, awaiting),
            "packages": [_package(package) for package in uow.media_buys.get_packages(media_buy_id)],
            "creative_assignments": [
                # The assignment's foreign key holds its creative row, so the lookup always finds it.
                _assignment(assignment, creatives[assignment.creative_id, assignment.principal_id])
                for assignment in assignments
            ],
            "workflow_steps": [_step(step) for step in steps],
            "approved_at": _iso(buy.approved_at),
            "approved_by": buy.approved_by,
            "confirmed_at": _iso(buy.confirmed_at),
            "updated_at": _iso(buy.updated_at),
        }


def list_pending_approvals(tenant_id: str, *, offset: int, limit: int) -> dict[str, Any]:
    """One page of what waits for the publisher's decision, newest first: the admin UI's two approval queues."""
    with MediaBuyUoW(tenant_id) as uow:
        assert uow.media_buys is not None and uow.workflows is not None and uow.creatives is not None
        steps = uow.workflows.list_awaiting_publisher(offset=offset, limit=limit)
        total = uow.workflows.count_awaiting_publisher()
        mappings = uow.workflows.mappings_for_steps([step.step_id for step in steps])
        requesters = {step.step_id: step.context.principal_id for step in steps}
        names = uow.workflows.principal_names(set(requesters.values()))
        linked = [mapping for links in mappings.values() for mapping in links]
        buys = {
            buy.media_buy_id: buy
            for buy in uow.media_buys.list_by_ids(
                [mapping.object_id for mapping in linked if mapping.object_type == "media_buy"]
            )
        }
        creatives = {
            (creative.creative_id, creative.principal_id): creative
            for creative in uow.creatives.admin_get_by_ids(
                [mapping.object_id for mapping in linked if mapping.object_type == "creative"]
            )
        }

        def concern(object_type: str, object_id: str, principal_id: str) -> dict[str, Any]:
            buyer_supplied: dict[str, Any] = {}
            if object_type == "media_buy" and object_id in buys:
                buyer_supplied = _buy_buyer_supplied(buys[object_id])
            elif object_type == "creative" and (object_id, principal_id) in creatives:
                buyer_supplied = {"name": creatives[object_id, principal_id].name}
            return {"object_type": object_type, "object_id": object_id, "buyer_supplied": buyer_supplied}

        items = [
            {
                **_step(step),
                "requested_by": {
                    "principal_id": requesters[step.step_id],
                    "name": names.get(requesters[step.step_id]),
                },
                "concerns": [
                    concern(mapping.object_type, mapping.object_id, requesters[step.step_id])
                    for mapping in mappings.get(step.step_id, [])
                ],
            }
            for step in steps
        ]
    return _page("pending_approvals", items, total, offset, limit)


def delivery_report(
    tenant_id: str, media_buy_id: str, *, start_date: date | None, end_date: date | None
) -> dict[str, Any]:
    """The delivery of one buy of the tenant: the figures the buy's owner gets from ``get_media_buy_delivery``.

    The same service function the buyer's tool runs (:func:`get_media_buy_delivery`, the
    buyer's pull: ``webhook_context=False``), as the buy's owner: the buy is found in the
    caller's tenant first, then read as its principal, as the delivery scheduler reads it
    (``delivery_for_media_buy``; that one names the buy's account, this one names none, and
    the buy is read on its own account either way). No dates: the last 30 days, as for the buyer. One date
    without the other is refused rather than silently replaced by that default, and so is a
    window longer than :data:`MAX_DELIVERY_DAYS`, before anything is read.

    When the ad server fails for the buy, the answer has no figures and one error code, and
    the shared function writes an ``adapter_delivery_failure`` audit row (with the
    adapter's error text) under the buy's principal, as it does for the buyer's own read.
    """
    if (start_date is None) != (end_date is None):
        raise AdCPValidationError(field="end_date" if end_date is None else "start_date")
    if start_date is not None and end_date is not None and end_date - start_date > timedelta(days=MAX_DELIVERY_DAYS):
        raise AdCPValidationError(field="end_date")
    with MediaBuyUoW(tenant_id) as uow:
        buy = _buy_or_not_found(uow, media_buy_id)
        principal_id = buy.principal_id
        buyer_supplied = _buy_buyer_supplied(buy)
    response = get_media_buy_delivery(
        GetMediaBuyDeliveryRequest(
            media_buy_ids=[media_buy_id],
            start_date=start_date.isoformat() if start_date else None,
            end_date=end_date.isoformat() if end_date else None,
        ),
        identity=identity_of(tenant_id, principal_id),
        webhook_context=False,
        # The buyer does not receive this read, so it takes no number from the buyer's sequence.
        counts_as_poll=False,
    )
    delivery = next(
        (entry for entry in response.media_buy_deliveries if entry.media_buy_id == media_buy_id),
        None,
    )
    return {
        "media_buy_id": media_buy_id,
        "status": enum_value(delivery.status) if delivery else None,
        "reporting_period": {
            "start": _iso(response.reporting_period.start),
            "end": _iso(response.reporting_period.end),
        },
        "totals": _delivery_totals(delivery.totals) if delivery else None,
        "by_package": [_package_delivery(package) for package in delivery.by_package] if delivery else [],
        "errors": [{"code": enum_value(error.code)} for error in response.errors or []],
        "buyer_supplied": buyer_supplied,
    }


def _buy_or_not_found(uow: MediaBuyUoW, media_buy_id: str) -> MediaBuy:
    """The tenant's buy *media_buy_id*; MEDIA_BUY_NOT_FOUND for an unknown id and for another tenant's buy alike."""
    assert uow.media_buys is not None
    buy = uow.media_buys.get_by_id(media_buy_id)
    if buy is None:
        raise AdCPMediaBuyNotFoundError(details=EntityRefDetails(media_buy_id=media_buy_id), field="media_buy_id")
    return buy


def _buy_buyer_supplied(buy: MediaBuy) -> dict[str, Any]:
    return {"name": buy.name, "po_number": (buy.raw_request or {}).get("po_number")}


def _buy_summary(buy: MediaBuy, awaiting_approval: bool) -> dict[str, Any]:
    return {
        "media_buy_id": buy.media_buy_id,
        "status": buy.status,
        # The principal's name as the publisher set it, recorded on the buy at create.
        "advertiser": {"principal_id": buy.principal_id, "name": buy.advertiser_name},
        "budget": float(buy.budget) if buy.budget is not None else None,
        "currency": buy.currency,
        # The columns are annotated with SQLAlchemy's ``Date`` type; their values are dates.
        "start_date": _iso(cast(date, buy.start_date)),
        "end_date": _iso(cast(date, buy.end_date)),
        "created_at": _iso(buy.created_at),
        "awaiting_approval": awaiting_approval,
        "buyer_supplied": _buy_buyer_supplied(buy),
    }


def _package(package: MediaPackage) -> dict[str, Any]:
    config = package.package_config or {}
    pricing = config.get("pricing_info") or {}
    return {
        "package_id": package.package_id,
        "product_id": config.get("product_id"),
        "budget": float(package.budget) if package.budget is not None else None,
        "paused": bool(config.get("paused", False)),
        "pricing": {
            "pricing_option_id": config.get("pricing_option_id"),
            **{key: pricing.get(key) for key in _PACKAGE_PRICING_KEYS},
        },
        "buyer_supplied": {"targeting_overlay": config.get("targeting_overlay")},
    }


def _assignment(assignment: CreativeAssignment, creative: Creative) -> dict[str, Any]:
    return {
        "creative_id": assignment.creative_id,
        "package_id": assignment.package_id,
        "weight": assignment.weight,
        "creative_status": creative.status,
        "buyer_supplied": {"name": creative.name},
    }


def _step(step: WorkflowStep) -> dict[str, Any]:
    kind = "policy_review" if step.step_type == "policy_review" else _KIND_OF_TOOL.get(step.tool_name or "", "other")
    return {
        "step_id": step.step_id,
        "kind": kind,
        "status": step.status,
        "created_at": _iso(step.created_at),
        "completed_at": _iso(step.completed_at),
    }


def _delivery_totals(totals: Any) -> dict[str, Any]:
    return {
        "impressions": totals.impressions,
        "spend": totals.spend,
        "clicks": totals.clicks,
        "ctr": totals.ctr,
        "conversions": totals.conversions,
        "conversion_value": totals.conversion_value,
        "viewability": totals.viewability,
    }


def _package_delivery(package: Any) -> dict[str, Any]:
    return {
        "package_id": package.package_id,
        "impressions": package.impressions,
        "spend": package.spend,
        "clicks": package.clicks,
        "pricing_model": enum_value(package.pricing_model),
        "rate": package.rate,
        "currency": package.currency,
    }


def _page(key: str, items: list[dict[str, Any]], total: int, offset: int, limit: int) -> dict[str, Any]:
    """A page of *items* under *key*, with the paging facts; ``next_offset`` is None on the last page."""
    following = offset + len(items)
    return {
        key: items,
        "total": total,
        "offset": offset,
        "limit": limit,
        "next_offset": following if following < total else None,
    }
