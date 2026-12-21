"""get_media_buy_delivery: clicks the ad server reports, each buy read on its own account, simulated figures.

Three obligations of the pinned AdCP 3.2.7 delivery report, graded through production with only
the ad server stood in (Google's SOAP client and report download for a GAM seller; nothing for
the mock adapter, which is the seller's own simulation):

* ``core/delivery-metrics.json``: ``clicks`` is "Total clicks" and ``ctr`` "Click-through rate
  (clicks/impressions)", both optional; get_media_buy_delivery.mdx lists clicks as "Format-
  dependent ... (if available)". A seller reports the clicks its ad server measured, and omits
  the field when the ad server measured none -- it does not invent a zero.
* ``get-media-buy-delivery-request.json`` ``account``: "Filter delivery data to a specific
  account. When omitted, returns data across all accessible accounts." sandbox.mdx: a sandbox
  request "MUST NOT make real ad platform API calls" and "MUST return realistic response shapes
  with simulated data". So a request naming no account may hold sandbox and live buys, and each
  is read on its own account; a request naming one account reads only that account's buys.
* sandbox.mdx: "simulated delivery metrics -- impressions, spend, pacing -- as if the campaign
  were running". The simulation is a function of the stored buy and the time asked about.

The GAM cases dispatch over REST so the seller resolves the caller and the account itself;
the response is read off the wire.
"""

from __future__ import annotations

import pytest

from src.adapters.mock_ad_server import MockAdServer
from tests.factories import AccountFactory, AgentAccountAccessFactory, MediaBuyFactory
from tests.factories.media_buy import days_from_today
from tests.harness import DeliveryPollEnv
from tests.harness.transport import Transport

ADVERTISER_ID = "3000001"
SANDBOX_ACCOUNT_ID = "acc_sandbox_dlv"


def _report_job_runs(env: DeliveryPollEnv) -> int:
    """How many report jobs the seller ran on the (stand-in) GAM network."""
    return env.mock["gam_client"].return_value.GetService("ReportService").runReportJob.call_count


def _deliveries_by_id(wire: dict) -> dict[str, dict]:
    return {delivery["media_buy_id"]: delivery for delivery in wire["media_buy_deliveries"]}


def _in_flight_buy(tenant, principal, media_buy_id: str, **overrides):
    fields = {"status": "active", "start_date": days_from_today(-10), "end_date": days_from_today(9), **overrides}
    return MediaBuyFactory(tenant=tenant, principal=principal, media_buy_id=media_buy_id, **fields)


def _sandbox_account(tenant, principal):
    account = AccountFactory(tenant=tenant, account_id=SANDBOX_ACCOUNT_ID, sandbox=True)
    AgentAccountAccessFactory(tenant=tenant, principal=principal, account=account)
    return account


def _gam_seller_with_live_buy(env: DeliveryPollEnv, *, impressions: int, spend: float, clicks: int):
    """A GAM seller whose report holds one row for the buyer's live buy ``mb_live``."""
    env.report_through_gam(advertiser_id=ADVERTISER_ID, impressions=impressions, spend=spend, clicks=clicks)
    tenant, principal = env.setup_default_data()
    live = _in_flight_buy(tenant, principal, "mb_live")
    env.book_as_reported_line_item(live.packages[0])
    return tenant, principal


@pytest.mark.requires_db
class TestClicksTheAdServerReports:
    def test_gam_clicks_reach_the_buy_its_package_and_the_aggregate(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            _gam_seller_with_live_buy(env, impressions=1200, spend=4.8, clicks=36)

            result = env.call_via(Transport.REST, media_buy_ids=["mb_live"])

            assert result.is_success, result.error
            wire = result.require_wire()
            delivery = _deliveries_by_id(wire)["mb_live"]
            assert delivery["totals"]["clicks"] == 36
            assert delivery["totals"]["ctr"] == pytest.approx(36 / 1200)
            assert [package["clicks"] for package in delivery["by_package"]] == [36]
            assert wire["aggregated_totals"]["clicks"] == 36

    def test_an_adapter_that_reports_no_clicks_leaves_the_field_out(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = env.setup_default_data()
            buy = _in_flight_buy(tenant, principal, "mb_noclicks")
            env.set_adapter_response(buy.media_buy_id, impressions=5000, spend=25.0, package_id="pkg_001")

            result = env.call_via(Transport.REST, media_buy_ids=[buy.media_buy_id])

            assert result.is_success, result.error
            wire = result.require_wire()
            delivery = _deliveries_by_id(wire)[buy.media_buy_id]
            assert "clicks" not in delivery["totals"]
            assert "ctr" not in delivery["totals"]
            assert all("clicks" not in package for package in delivery["by_package"])
            assert "clicks" not in wire["aggregated_totals"]

    def test_a_scheduled_webhook_report_carries_the_clicks(self, integration_db):
        from src.core.tools.media_buy_delivery import delivery_for_media_buy

        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = env.setup_default_data()
            buy = _in_flight_buy(tenant, principal, "mb_hook")
            env.set_adapter_response(buy.media_buy_id, impressions=8000, spend=40.0, package_id="pkg_001", clicks=24)
            env._commit_factory_data()

            report = delivery_for_media_buy(
                buy, start_date=days_from_today(-10).isoformat(), end_date=days_from_today(1).isoformat()
            )

            assert report.errors is None, report.errors
            delivery = report.media_buy_deliveries[0]
            assert delivery.totals.clicks == 24
            assert delivery.totals.ctr == pytest.approx(24 / 8000)
            assert report.aggregated_totals.clicks == 24


@pytest.mark.requires_db
class TestEachBuyIsReadOnItsOwnAccount:
    def test_without_an_account_a_sandbox_buy_never_reaches_the_live_ad_server(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _gam_seller_with_live_buy(env, impressions=1200, spend=4.8, clicks=36)
            _sandbox_account(tenant, principal)
            _in_flight_buy(tenant, principal, "mb_sandbox", account_id=SANDBOX_ACCOUNT_ID)

            result = env.call_via(Transport.REST, media_buy_ids=["mb_live", "mb_sandbox"])

            assert result.is_success, result.error
            deliveries = _deliveries_by_id(result.require_wire())
            assert deliveries["mb_live"]["totals"]["impressions"] == 1200
            # GAM holds no line item for the sandbox buy and would report it at zero; the
            # simulating adapter reports an in-flight buy as delivering.
            assert deliveries["mb_sandbox"]["totals"]["impressions"] > 0
            # One report job: the live buy's. The sandbox buy cost GAM nothing.
            assert _report_job_runs(env) == 1

    def test_a_live_buy_asked_for_under_the_sandbox_account_is_not_that_accounts(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _gam_seller_with_live_buy(env, impressions=1200, spend=4.8, clicks=36)
            _sandbox_account(tenant, principal)

            result = env.call_via(Transport.REST, media_buy_ids=["mb_live"], account={"account_id": SANDBOX_ACCOUNT_ID})

            assert result.is_success, result.error
            wire = result.require_wire()
            assert wire["media_buy_deliveries"] == []
            assert [(error["code"], error["details"]["media_buy_id"]) for error in wire["errors"]] == [
                ("MEDIA_BUY_NOT_FOUND", "mb_live")
            ]
            assert _report_job_runs(env) == 0

    def test_a_named_live_account_reads_only_its_own_buys(self, integration_db):
        from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID

        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _gam_seller_with_live_buy(env, impressions=1200, spend=4.8, clicks=36)
            _sandbox_account(tenant, principal)
            _in_flight_buy(tenant, principal, "mb_sandbox", account_id=SANDBOX_ACCOUNT_ID)

            result = env.call_via(
                Transport.REST,
                media_buy_ids=["mb_live", "mb_sandbox"],
                account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            )

            assert result.is_success, result.error
            wire = result.require_wire()
            assert list(_deliveries_by_id(wire)) == ["mb_live"]
            assert [(error["code"], error["details"]["media_buy_id"]) for error in wire["errors"]] == [
                ("MEDIA_BUY_NOT_FOUND", "mb_sandbox")
            ]


@pytest.fixture
def fresh_mock_process(monkeypatch):
    """The mock adapter's in-memory store as a process that did not create the buys has it: empty."""
    monkeypatch.setattr(MockAdServer, "_media_buys", {})


def _mock_seller(env: DeliveryPollEnv):
    """A tenant whose ad server is the mock adapter, answered by production's ``get_adapter``."""
    tenant, principal = env.setup_default_data()
    env.sell_through_tenant_adapter()
    return tenant, principal


def _simulated(env: DeliveryPollEnv, media_buy_id: str, **request) -> dict:
    result = env.call_via(Transport.REST, media_buy_ids=[media_buy_id], **request)
    assert result.is_success, result.error
    wire = result.require_wire()
    assert "errors" not in wire, wire.get("errors")
    return _deliveries_by_id(wire)[media_buy_id]


@pytest.mark.requires_db
@pytest.mark.usefixtures("fresh_mock_process")
class TestSimulatedDeliveryFollowsTheStoredBuy:
    """The default package: budget 5000.00, CPM at 5.00 (``MediaBuyFactory``)."""

    def test_an_approved_buy_that_has_not_started_has_delivered_nothing(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _mock_seller(env)
            MediaBuyFactory(
                tenant=tenant,
                principal=principal,
                media_buy_id="mb_future",
                status="approved",
                start_date=days_from_today(5),
                end_date=days_from_today(30),
            )

            delivery = _simulated(env, "mb_future")

            assert delivery["status"] == "pending_start"
            assert (delivery["totals"]["impressions"], delivery["totals"]["spend"]) == (0, 0)

    def test_mid_flight_spend_follows_the_package_price_and_repeats(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _mock_seller(env)
            _in_flight_buy(tenant, principal, "mb_mid")

            first = _simulated(env, "mb_mid")
            second = _simulated(env, "mb_mid")

            totals = first["totals"]
            # 10 of 20 days have passed: about half the 5000.00 budget, never more.
            assert 0.4 * 5000 <= totals["spend"] <= 0.55 * 5000
            assert totals["impressions"] == pytest.approx(totals["spend"] / 5.0 * 1000, abs=1)
            assert 0 < totals["clicks"] < 0.01 * totals["impressions"]
            assert totals["clicks"] == sum(package["clicks"] for package in first["by_package"])
            assert (second["totals"], second["by_package"]) == (first["totals"], first["by_package"])

    def test_an_ended_flight_spent_about_its_budget_and_never_more(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _mock_seller(env)
            _in_flight_buy(tenant, principal, "mb_done", start_date=days_from_today(-30), end_date=days_from_today(-11))

            delivery = _simulated(
                env,
                "mb_done",
                status_filter="completed",
                start_date=days_from_today(-30).isoformat(),
                end_date=days_from_today(-10).isoformat(),
            )

            assert 0.9 * 5000 <= delivery["totals"]["spend"] <= 5000

    def test_a_past_window_reports_only_what_that_window_delivered(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _mock_seller(env)
            _in_flight_buy(
                tenant, principal, "mb_window", start_date=days_from_today(-30), end_date=days_from_today(-11)
            )

            first_half = _simulated(
                env,
                "mb_window",
                status_filter="completed",
                start_date=days_from_today(-30).isoformat(),
                end_date=days_from_today(-20).isoformat(),
            )
            whole = _simulated(
                env,
                "mb_window",
                status_filter="completed",
                start_date=days_from_today(-30).isoformat(),
                end_date=days_from_today(-10).isoformat(),
            )

            assert 0.4 * whole["totals"]["spend"] <= first_half["totals"]["spend"] <= 0.6 * whole["totals"]["spend"]

    def test_a_rejected_buy_reports_no_delivery(self, integration_db):
        with DeliveryPollEnv(tenant_id="t_dlv", principal_id="p_dlv") as env:
            tenant, principal = _mock_seller(env)
            _in_flight_buy(tenant, principal, "mb_rejected", status="rejected")

            delivery = _simulated(env, "mb_rejected")

            assert (delivery["totals"]["impressions"], delivery["totals"]["spend"]) == (0, 0)
