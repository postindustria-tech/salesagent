"""The media buy page's Delivery Metrics card: where its figures come from and how they read."""

from __future__ import annotations

import re
from unittest.mock import patch

import pytest

from src.adapters.mock_ad_server import MockAdServer
from src.core.schemas import AdapterGetMediaBuyDeliveryResponse, DeliveryTotals
from tests.factories import AccountFactory, AdapterConfigFactory, MediaBuyFactory, PrincipalFactory, TenantFactory
from tests.factories.media_buy import days_from_today
from tests.helpers.media_buy_approval import login_as

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


def _in_flight_buy(tenant, **fields):
    return MediaBuyFactory(
        tenant=tenant,
        principal=PrincipalFactory(tenant=tenant),
        status="active",
        start_date=days_from_today(-10),
        end_date=days_from_today(9),
        **fields,
    )


def _metric(client, tenant, buy, label: str) -> str:
    """The value the card shows beside *label*."""
    login_as(client, tenant_id=tenant.tenant_id)
    response = client.get(f"/tenant/{tenant.tenant_id}/media-buy/{buy.media_buy_id}")
    assert response.status_code == 200, response.data
    html = response.get_data(as_text=True)
    row = re.search(rf'<span class="label">{label}:</span>\s*<span class="value">([^<]*)</span>', html)
    assert row is not None, f"the page shows no {label} metric"
    return row.group(1).strip()


def test_the_click_rate_reads_as_a_percentage(admin_client, factory_session):
    """``DeliveryTotals.ctr`` is clicks/impressions (a fraction); the card prints a percent sign."""
    tenant = TenantFactory()
    buy = _in_flight_buy(tenant)

    def reported(self, media_buy_id, date_range, today, *, booked=None):
        return AdapterGetMediaBuyDeliveryResponse(
            media_buy_id=media_buy_id,
            reporting_period=date_range,
            totals=DeliveryTotals(impressions=1200, spend=4.8, clicks=36, ctr=36 / 1200),
            by_package=[],
            currency="USD",
        )

    with patch.object(MockAdServer, "get_media_buy_delivery", reported):
        assert _metric(admin_client, tenant, buy, "CTR") == "3.00%"


def test_a_sandbox_buy_is_read_from_the_simulation_not_the_live_ad_server(admin_client, factory_session):
    tenant = TenantFactory(ad_server="google_ad_manager")
    AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager")
    buy = _in_flight_buy(tenant, account_id=AccountFactory(tenant=tenant, sandbox=True).account_id)

    with patch("src.core.helpers.adapter_helpers.GoogleAdManager") as live_ad_server:
        impressions = _metric(admin_client, tenant, buy, "Impressions")

    assert int(impressions.replace(",", "")) > 0
    live_ad_server.assert_not_called()
