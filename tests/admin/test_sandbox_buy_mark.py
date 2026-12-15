"""The admin UI tells the publisher's approver which media buys are simulated.

A buy on a sandbox account (``accounts.sandbox``) is served by the simulating adapter,
so approving it creates nothing in the ad server. The workflows list, the media buy
page and the approval message must say so; a buy on a regular account (``sandbox``
false or null) or on no account at all shows none of it.
"""

from __future__ import annotations

import re
from unittest.mock import patch

import pytest

from src.admin.app import create_app
from src.core.database.repositories import MediaBuyRepository
from tests.factories import AccountFactory, MediaBuyFactory, PrincipalFactory, TenantFactory
from tests.helpers.media_buy_approval import ADAPTER_BOUNDARY, adapter_success, login_as, seed_pending_buy

app = create_app()

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

SANDBOX_NOTICE = "nothing is created in the ad server"
SANDBOX_APPROVED = "Media buy approved as a simulated (sandbox) buy. No order was created in the ad server."
REGULAR_APPROVED = "Media buy approved and order created successfully"


@pytest.fixture
def client():
    """Flask test client with test configuration."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SESSION_COOKIE_PATH"] = "/"
    with app.test_client() as test_client:
        yield test_client


class TestSandboxPredicate:
    """The repository decides from the buy's own account row."""

    def test_only_a_buy_on_a_sandbox_account_is_a_sandbox_buy(self, factory_session):
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        buys = {
            sandbox: MediaBuyFactory(
                tenant=tenant, principal=principal, account_id=AccountFactory(tenant=tenant, sandbox=sandbox).account_id
            ).media_buy_id
            for sandbox in (True, False, None)
        }
        no_account = MediaBuyFactory(tenant=tenant, principal=principal, account_id=None).media_buy_id

        repository = MediaBuyRepository(factory_session, tenant.tenant_id)

        assert repository.sandbox_media_buy_ids([*buys.values(), no_account]) == {buys[True]}


class TestWorkflowsListMarksSandboxBuys:
    def _row(self, client, seeded) -> str:
        login_as(client, tenant_id=seeded.tenant_id)
        html = client.get(f"/tenant/{seeded.tenant_id}/workflows").get_data(as_text=True)
        row = re.search(rf'<tr id="{re.escape(seeded.media_buy_id)}".*?</tr>', html, re.DOTALL)
        assert row is not None, "the workflows page shows no row for the buy"
        return row.group(0)

    def test_a_sandbox_buy_carries_a_sandbox_badge(self, client, factory_session):
        row = self._row(client, seed_pending_buy(starts_in_days=7, sandbox_account=True))
        assert re.search(r'<span class="status status-sandbox"[^>]*>Sandbox</span>', row), row

    def test_a_regular_buy_carries_no_sandbox_badge(self, client, factory_session):
        row = self._row(client, seed_pending_buy(starts_in_days=7))
        assert "Sandbox" not in row, row


class TestMediaBuyPageWarnsBeforeApproval:
    def _page(self, client, seeded) -> str:
        login_as(client, tenant_id=seeded.tenant_id)
        response = client.get(f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}")
        assert response.status_code == 200, response.data
        return response.get_data(as_text=True)

    def test_a_sandbox_buy_page_says_the_buy_is_simulated(self, client, factory_session):
        html = self._page(client, seed_pending_buy(starts_in_days=7, sandbox_account=True))
        notice = re.search(r'<div class="alert alert-sandbox" id="sandbox-notice">.*?</div>', html, re.DOTALL)
        assert notice is not None, "the page shows no sandbox notice"
        assert "sandbox account" in notice.group(0)
        assert SANDBOX_NOTICE in notice.group(0)
        assert "delivery numbers are not real" in notice.group(0)
        # Shown before the approver reaches the Approve button.
        assert html.index('id="sandbox-notice"') < html.index('id="approveBtn"')

    def test_a_regular_buy_page_has_no_sandbox_notice(self, client, factory_session):
        html = self._page(client, seed_pending_buy(starts_in_days=7))
        assert 'id="sandbox-notice"' not in html
        assert 'id="approveBtn"' in html

    @staticmethod
    def _approve_confirmation(html: str) -> str:
        confirmation = re.search(
            r'data-confirm="([^"]*)"[^>]*>\s*<input type="hidden" name="action" value="approve">', html
        )
        assert confirmation is not None, "the page has no Approve form with a confirmation text"
        return confirmation.group(1)

    def test_the_approve_confirmation_of_a_sandbox_buy_says_it_is_simulated(self, client, factory_session):
        confirmation = self._approve_confirmation(
            self._page(client, seed_pending_buy(starts_in_days=7, sandbox_account=True))
        )
        assert "sandbox media buy" in confirmation
        assert "nothing is created in the ad server" in confirmation
        assert "create orders" not in confirmation

    def test_the_approve_confirmation_of_a_regular_buy_still_names_the_order(self, client, factory_session):
        confirmation = self._approve_confirmation(self._page(client, seed_pending_buy(starts_in_days=7)))
        assert "create orders and line items in the ad server" in confirmation
        assert "sandbox" not in confirmation

    @staticmethod
    def _progress_steps(html: str) -> list[str]:
        """The step labels of the window shown while an approval runs."""
        block = re.search(r'<div id="progressSteps"[^>]*>(.*?)</div>\s*</div>\s*`;', html, re.DOTALL)
        assert block is not None, "the page has no approval progress window"
        return [label.strip() for label in re.findall(r'class="progress-step"[^>]*>⏳ ([^<]+)</div>', block.group(1))]

    def test_the_progress_window_of_a_sandbox_buy_names_no_ad_server_step(self, client, factory_session):
        steps = self._progress_steps(self._page(client, seed_pending_buy(starts_in_days=7, sandbox_account=True)))
        assert steps == ["Approving the simulated buy...", "Finalizing..."]

    def test_the_progress_window_of_a_regular_buy_keeps_the_ad_server_steps(self, client, factory_session):
        steps = self._progress_steps(self._page(client, seed_pending_buy(starts_in_days=7)))
        assert steps == [
            "Creating order in ad server...",
            "Creating line items...",
            "Uploading creatives...",
            "Approving order...",
            "Finalizing...",
        ]


class TestApprovalMessage:
    def _approve(self, client, seeded) -> list[tuple[str, str]]:
        login_as(client, tenant_id=seeded.tenant_id, email="approver@example.com")
        with patch(ADAPTER_BOUNDARY, side_effect=adapter_success):
            response = client.post(
                f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}/approve",
                data={"action": "approve", "step_id": seeded.step_id},
            )
        assert response.status_code == 302, response.data
        with client.session_transaction() as flask_session:
            return flask_session.get("_flashes", [])

    def test_approving_a_sandbox_buy_says_no_order_was_created(self, client, factory_session):
        flashes = self._approve(client, seed_pending_buy(starts_in_days=7, sandbox_account=True))
        assert flashes == [("success", SANDBOX_APPROVED)]

    def test_approving_a_regular_buy_keeps_the_order_created_message(self, client, factory_session):
        flashes = self._approve(client, seed_pending_buy(starts_in_days=7))
        assert flashes == [("success", REGULAR_APPROVED)]


class TestWorkflowStepApprovalMessage:
    """The workflows dashboard approves a buy through its own route, with its own message."""

    def _approve(self, client, seeded) -> list[tuple[str, str]]:
        login_as(client, tenant_id=seeded.tenant_id, email="approver@example.com")
        with patch(ADAPTER_BOUNDARY, side_effect=adapter_success):
            response = client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        assert response.status_code == 200, response.data
        with client.session_transaction() as flask_session:
            return flask_session.get("_flashes", [])

    def test_approving_a_sandbox_buy_says_no_order_was_created(self, client, factory_session):
        flashes = self._approve(client, seed_pending_buy(starts_in_days=7, sandbox_account=True))
        assert flashes == [("success", SANDBOX_APPROVED)]

    def test_approving_a_regular_buy_keeps_the_media_buy_created_message(self, client, factory_session):
        flashes = self._approve(client, seed_pending_buy(starts_in_days=7))
        assert flashes == [("success", "Workflow step approved and media buy created successfully")]
