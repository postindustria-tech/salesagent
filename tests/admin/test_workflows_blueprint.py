"""Integration tests for the workflows admin blueprint.

Tests workflow list, approval, and rejection via Flask test client.
Requires PostgreSQL (integration_db fixture).
"""

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select

from src.admin.app import create_app
from src.core.database.database_session import get_db_session
from src.core.database.models import Context, PersistedMediaBuyStatus, Principal, Tenant, WorkflowStep
from src.core.database.repositories import MediaBuyRepository
from src.core.database.repositories.workflow import WorkflowRepository
from src.core.resolved_identity import AccountIdentity
from src.core.schemas import GetTaskStatusRequest, GetTaskStatusResponse
from src.core.tools.task_management import _get_task_status_impl
from tests.factories import MediaBuyFactory
from tests.factories.principal import plaintext_token_for
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.helpers.gam_client import gam_line_item, stub_gam_client
from tests.helpers.media_buy_approval import (
    ADAPTER_BOUNDARY,
    SeededBuy,
    adapter_success,
    login_as,
    pending_media_buy,
    seed_pending_buy,
)
from tests.helpers.media_buy_write_seam import (
    MediaBuyState,
    assert_status_move_carried_bookkeeping,
    read_media_buy_state,
)
from tests.utils.database_helpers import create_tenant_with_timestamps
from tests.utils.tenant_setup import onboard_gam

app = create_app()

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

_TENANT_ID = "wf_test_tenant"


@pytest.fixture
def client():
    """Flask test client with test configuration."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SESSION_COOKIE_PATH"] = "/"
    with app.test_client() as client:
        yield client


@pytest.fixture
def test_tenant(integration_db):
    """Create a test tenant with principal for workflow tests."""
    with get_db_session() as session:
        try:
            session.execute(
                delete(WorkflowStep).where(
                    WorkflowStep.context_id.in_(select(Context.context_id).where(Context.tenant_id == _TENANT_ID))
                )
            )
            session.execute(delete(Context).where(Context.tenant_id == _TENANT_ID))
            session.execute(delete(Principal).where(Principal.tenant_id == _TENANT_ID))
            session.execute(delete(Tenant).where(Tenant.tenant_id == _TENANT_ID))
            session.commit()
        except Exception:
            session.rollback()

        tenant = create_tenant_with_timestamps(
            tenant_id=_TENANT_ID,
            name="Workflow Test Tenant",
            subdomain="wf-test",
            ad_server="mock",
            is_active=True,
        )
        session.add(tenant)

        principal = Principal.with_token(
            plaintext_token_for("wf_test_principal"),
            tenant_id=_TENANT_ID,
            principal_id="wf_test_principal",
            name="Workflow Test Principal",
            platform_mappings={"mock": {"advertiser_id": "test_advertiser"}},
        )
        session.add(principal)
        session.commit()

    return _TENANT_ID


def _auth_session(client, tenant_id):
    """Set up authenticated super-admin session for test client."""
    login_as(client, tenant_id=tenant_id)


def _create_context_and_step(tenant_id: str, status: str = "pending_approval") -> tuple[str, str]:
    """Create a Context + WorkflowStep and return (context_id, step_id)."""
    context_id = f"ctx_{uuid.uuid4().hex[:12]}"
    step_id = f"step_{uuid.uuid4().hex[:12]}"
    now = datetime.now(UTC)
    with get_db_session() as session:
        context = Context(
            context_id=context_id,
            tenant_id=tenant_id,
            principal_id="wf_test_principal",
            conversation_history=[],
            created_at=now,
            last_activity_at=now,
        )
        session.add(context)
        step = WorkflowStep(
            step_id=step_id,
            context_id=context_id,
            step_type="approval",
            tool_name="create_media_buy",
            status=status,
            owner="principal",
            request_data={},
            created_at=now,
        )
        session.add(step)
        session.commit()
    return context_id, step_id


class TestWorkflowsList:
    """Test the workflows list page."""

    def test_list_returns_200(self, client, test_tenant):
        """GET /tenant/<tid>/workflows returns 200."""
        _auth_session(client, test_tenant)
        response = client.get(f"/tenant/{test_tenant}/workflows")
        assert response.status_code == 200

    def test_list_shows_pending_steps(self, client, test_tenant):
        """After creating a pending step, the list page shows it."""
        _auth_session(client, test_tenant)
        _create_context_and_step(test_tenant, status="pending_approval")

        response = client.get(f"/tenant/{test_tenant}/workflows")
        html = response.data.decode()
        assert "pending_approval" in html or "pending" in html.lower()


class TestWorkflowApproval:
    """Test workflow step approval."""

    def test_approve_step_sets_status_approved(self, client, test_tenant):
        """POST approve sets the step status to 'approved'."""
        _auth_session(client, test_tenant)
        context_id, step_id = _create_context_and_step(test_tenant, status="pending_approval")

        response = client.post(
            f"/tenant/{test_tenant}/workflows/{context_id}/steps/{step_id}/approve",
            content_type="application/json",
            json={},
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data.get("success") is True

        with get_db_session() as session:
            step = session.get(WorkflowStep, step_id)
        assert step is not None
        assert step.status == "approved"

    def test_approve_nonexistent_step_returns_404(self, client, test_tenant):
        """POST approve for a nonexistent step returns 404."""
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/workflows/fake_ctx/steps/nonexistent_step/approve",
            content_type="application/json",
            json={},
        )
        assert response.status_code == 404


class TestWorkflowRejection:
    """Test workflow step rejection."""

    def test_reject_step_sets_status_rejected(self, client, test_tenant):
        """POST reject sets the step status to 'rejected'."""
        _auth_session(client, test_tenant)
        context_id, step_id = _create_context_and_step(test_tenant, status="pending_approval")

        response = client.post(
            f"/tenant/{test_tenant}/workflows/{context_id}/steps/{step_id}/reject",
            content_type="application/json",
            json={"reason": "Does not meet requirements"},
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data.get("success") is True

        with get_db_session() as session:
            step = session.get(WorkflowStep, step_id)
        assert step is not None
        assert step.status == "rejected"
        assert step.error_message == "Does not meet requirements"

    def test_reject_step_without_reason_uses_default(self, client, test_tenant):
        """POST reject without a reason body still succeeds (uses default message)."""
        _auth_session(client, test_tenant)
        context_id, step_id = _create_context_and_step(test_tenant, status="pending_approval")

        response = client.post(
            f"/tenant/{test_tenant}/workflows/{context_id}/steps/{step_id}/reject",
            content_type="application/json",
            json={},
        )
        assert response.status_code == 200

        with get_db_session() as session:
            step = session.get(WorkflowStep, step_id)
        assert step.status == "rejected"

    def test_reject_nonexistent_step_returns_404(self, client, test_tenant):
        """POST reject for a nonexistent step returns 404."""
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/workflows/fake_ctx/steps/nonexistent_step/reject",
            content_type="application/json",
            json={"reason": "test"},
        )
        assert response.status_code == 404


class TestWorkflowApprovalMovesMediaBuy:
    """Approving a media-buy workflow step moves the buy — with its mutation bookkeeping.

    The status write these tests grade lives in ``execute_approved_media_buy``, which is
    the SOLE post-adapter writer: it owns ``revision`` (the buyer's optimistic-concurrency
    token, which must strictly increase on every mutation) and ``confirmed_at`` (the instant
    the seller committed, stamped once on the first committed status). The route no longer
    touches the row at all.

    So the callee is exactly what must NOT be mocked here — patching it removes the only
    writer, and every assertion below would then be grading a mock. The one seam these
    tests stub is the AD-SERVER boundary. That was the original defect: these tests patched
    ``execute_approved_media_buy`` and asserted the route's own write, which is how the
    callee and the three routes came to disagree about the final status without anything
    going red.
    """

    def test_approve_waiting_on_creatives_bumps_revision(self, client, factory_session):
        """The pending_creatives branch: the buy moved, and the ad server was never contacted."""
        from tests.factories import CreativeAssignmentFactory, CreativeFactory

        seeded = seed_pending_buy(starts_in_days=7)
        _auth_session(client, seeded.tenant_id)

        before = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert before.confirmed_at is None, "fixture must start with an unstamped confirmation instant"

        creative = CreativeFactory(tenant=seeded.tenant, principal=seeded.principal, status="pending")
        CreativeAssignmentFactory(creative=creative, media_buy=seeded.media_buy, package_id="pkg_wf_1")

        with patch(ADAPTER_BOUNDARY) as adapter_boundary:
            response = client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        assert response.status_code == 200, response.data

        # The whole point of holding a buy is that nothing is created downstream. An
        # order in the ad server for a buy whose creatives are unapproved is the failure
        # this branch exists to prevent, and only the boundary can testify to it.
        adapter_boundary.assert_not_called()

        after = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_approval", revision=before.revision, confirmed_at=None),
            after,
            expected_status="pending_creatives",
            # confirms=False: pending_creatives is a HOLD, not a commitment. The buy is
            # waiting on creative approval and the ad server has not been contacted, so
            # there is nothing to record. Was confirms=True, which graded the defect Chris
            # reproduced in round 6 (B3): the hold stamped a write-once, buyer-visible
            # confirmed_at, and a buy that later failed ended `failed` still carrying it.
            # The pin decides it -- create-media-buy-response.json @ 3.1.1 says null "in
            # deferred or manual-approval flows until seller commitment occurs".
            confirms=False,
            subject="approve with an unapproved creative",
        )
        # confirmed_at is NOT asserted again here. The helper above already grades it
        # under confirms=False, with a stronger message than a hand-rolled copy carries.
        # This used to be a second, inverted assertion claiming pending_creatives was
        # seller-committed -- a duplicate oracle that had to be found and flipped
        # separately when the membership was corrected.

    def test_approve_schedules_buy_and_bumps_revision(self, client, factory_session):
        """The scheduled branch: a buy approved BEFORE its flight window opens.

        The status this write persists is the flight-window rule's answer, not a
        constant. The sibling test below grades the inside-window answer, and the two
        together pin that the rule is consulted at all: replace the resolved status with
        a bare ``PersistedMediaBuyStatus.SCHEDULED`` and this test stays green while its
        sibling reddens.
        """
        seeded = seed_pending_buy(starts_in_days=7)
        _auth_session(client, seeded.tenant_id)

        before = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert before.confirmed_at is None, "fixture must start with an unstamped confirmation instant"

        with patch(ADAPTER_BOUNDARY, side_effect=adapter_success):
            response = client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        assert response.status_code == 200, response.data

        after = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert after.approved_by == "test@example.com"
        assert after.approved_at is not None
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_approval", revision=before.revision, confirmed_at=None),
            after,
            expected_status="scheduled",
            confirms=True,
            subject="approving the media-buy workflow step",
        )
        # This is the manual-approval path: before this write the buy had no confirmation
        # instant at all, and 'scheduled' is a seller-confirmed status.
        assert after.confirmed_at is not None, (
            "an admin-approved buy must carry the instant the seller committed; "
            "confirmed_at is still NULL after approval"
        )

    def test_approve_inside_the_flight_window_activates_rather_than_schedules(self, client, factory_session):
        """The active branch: a buy approved INSIDE its window is serving, not scheduled.

        This is the case the route got wrong when it wrote ``scheduled`` unconditionally.
        The wire projection and the sweep corrected it downstream, which is why nothing
        caught it — but the column disagreed with the calendar.
        """
        seeded = seed_pending_buy(starts_in_days=-1)
        _auth_session(client, seeded.tenant_id)

        before = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)

        with patch(ADAPTER_BOUNDARY, side_effect=adapter_success):
            response = client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        assert response.status_code == 200, response.data

        after = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert_status_move_carried_bookkeeping(
            MediaBuyState(status="pending_approval", revision=before.revision, confirmed_at=None),
            after,
            expected_status="active",
            confirms=True,
            subject="approving a buy inside its flight window",
        )
        assert after.status == "active", (
            "a buy approved inside its flight window is serving; persisting 'scheduled' "
            "makes the column disagree with the calendar"
        )

    def test_approval_from_another_tenants_session_is_refused(self, client, factory_session):
        """@require_tenant_access() on approve_workflow_step is graded here.

        Nothing graded it: deleting the decorator left the admin suite green, because
        every other test in this file authenticates as a super_admin, who is allowed
        across tenants by design. Only a tenant-SCOPED session can tell the decorator
        apart from its absence.

        The assertion is the media buy's state, not the status code. A route that
        redirects to a login page still returns 200 for the redirect target, so
        "did the write happen" is the question that cannot be answered two ways.
        """
        seeded = seed_pending_buy(starts_in_days=7)

        # A session scoped to a DIFFERENT tenant, and not a super admin.
        login_as(client, tenant_id="some_other_tenant", email="outsider@example.com", super_admin=False)

        before = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        with patch(ADAPTER_BOUNDARY, side_effect=adapter_success):
            client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )

        after = read_media_buy_state(seeded.tenant_id, seeded.media_buy_id, session=factory_session)
        assert after.status == before.status, (
            f"a session scoped to another tenant moved this buy from {before.status!r} to "
            f"{after.status!r}; require_tenant_access() is not holding"
        )
        assert after.confirmed_at is None, "an outsider's request stamped the seller-commitment instant"


def _submit_pause_for_approval(
    *, gam_line_item_id: str | None = None, buy_status: str = "active"
) -> tuple[SeededBuy, AccountIdentity]:
    """A buy of a seller that approves updates by hand, with the buyer's pause submitted.

    The buy is active, or in ``buy_status``.

    The pause goes through production's ``update_media_buy`` on the seller's real adapter, so
    the step the returned ``SeededBuy`` names is the task the buyer was given, in the state
    the tool leaves it. Returns the buyer's identity too, for reading the task back as the buyer.

    The seller runs the Mock adapter, or, given ``gam_line_item_id``, Google Ad Manager with
    the buy's one package booked as that line item; the caller then stands in Google's
    client (``GAM_CLIENT_PATCH["gam_client"]``).

    Requires the factories to be bound to a session (the ``factory_session`` fixture).
    """
    from src.core.resolved_identity import identity_of
    from src.core.tools.media_buy_update import _update_media_buy_impl
    from tests.factories import (
        AdapterConfigFactory,
        MediaPackageFactory,
        PricingOptionFactory,
        PrincipalFactory,
        ProductFactory,
        TenantFactory,
    )
    from tests.factories.request import UpdateMediaBuyRequestFactory

    suffix = uuid.uuid4().hex[:8]
    tenant = TenantFactory(tenant_id=f"t_upd_{suffix}", ad_server="mock")
    if gam_line_item_id is None:
        AdapterConfigFactory(tenant=tenant, adapter_type="mock", mock_manual_approval_required=True)
        principal = PrincipalFactory(tenant=tenant, principal_id=f"p_upd_{suffix}")
    else:
        onboard_gam(tenant, trafficker_id="2000001").gam_manual_approval_required = True
        principal = PrincipalFactory(
            tenant=tenant,
            principal_id=f"p_upd_{suffix}",
            platform_mappings={"google_ad_manager": {"advertiser_id": "3000001"}},
        )
    product = ProductFactory(tenant=tenant, product_id=f"prod_upd_{suffix}")
    PricingOptionFactory(product=product)
    media_buy = pending_media_buy(
        tenant=tenant,
        principal=principal,
        package={"product_id": product.product_id, "budget": 5000.0, "pricing_option_id": "cpm_usd_fixed"},
        starts_in_days=-1,
        flight_days=30,
        media_buy_id=f"mb_upd_{suffix}",
        status=buy_status,
    )
    package = MediaPackageFactory(media_buy=media_buy, package_id=f"pkg_upd_{suffix}")
    if gam_line_item_id is not None:
        package.package_config = {**package.package_config, "platform_line_item_id": gam_line_item_id}
    MediaBuyFactory._meta.sqlalchemy_session.commit()

    identity = identity_of(tenant.tenant_id, principal.principal_id, media_buy.account_id)
    submitted = _update_media_buy_impl(
        UpdateMediaBuyRequestFactory(
            media_buy_id=media_buy.media_buy_id,
            account={"account_id": media_buy.account_id},
            paused=True,
        ),
        identity,
    )
    assert submitted.status == "submitted", f"the fixture's pause must await approval; it answered {submitted.status}"
    step = WorkflowRepository(MediaBuyFactory._meta.sqlalchemy_session, tenant.tenant_id).get_step_by_id(
        submitted.task_id
    )
    return SeededBuy(tenant, principal, media_buy, step.context_id, step.step_id), identity


def _task_as_buyer(task_id: str, identity: AccountIdentity) -> GetTaskStatusResponse:
    """What ``get_task_status`` answers the buyer for *task_id*, with its result."""
    return asyncio.run(_get_task_status_impl(GetTaskStatusRequest(task_id=task_id, include_result=True), identity))


class TestWorkflowDecisionOnMediaBuyUpdate:
    """The seller's decision on a submitted ``update_media_buy`` reaches the buy and the buyer's task.

    A seller that approves updates by hand answers a pause with a ``submitted`` task and
    applies nothing. Approving that task's step applies the stored request: the ad server is
    asked to pause, the buy reads paused, and the task is ``completed`` with the update's
    result (AdCP enums/task-status.json: "Task has been successfully completed"). Rejecting it
    changes nothing on the buy and the task is ``rejected`` ("The agent declined the request").

    Nothing of ours is patched: the route, the update, both units of work and the Mock
    adapter run for real.
    """

    def test_approving_a_submitted_pause_pauses_the_buy_and_completes_the_task(self, client, factory_session):
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)
        assert _task_as_buyer(seeded.step_id, buyer).status == "input-required"

        response = client.post(
            f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
            content_type="application/json",
            json={},
        )
        assert response.status_code == 200, response.data

        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert media_buy.is_paused is True, "the seller approved the pause, and the buy is still not paused"

        task = _task_as_buyer(seeded.step_id, buyer)
        assert task.status == "completed", f"the seller approved the pause, and the buyer's task reads {task.status}"
        assert task.result is not None
        assert (task.result["media_buy_id"], task.result["media_buy_status"]) == (seeded.media_buy_id, "paused")

    def test_approving_a_submitted_pause_pauses_the_line_item_in_google_ad_manager(self, client, factory_session):
        """The real GoogleAdManager adapter runs; only Google's SOAP client is stood in.

        The adapter asks for the seller's approval of an update itself, as the tool does.
        The approval is given once, so the approved pause reaches the line item.
        """
        gam = stub_gam_client(line_items=[gam_line_item("booked package", item_id="7000001")])
        with patch(GAM_CLIENT_PATCH["gam_client"], return_value=gam):
            seeded, buyer = _submit_pause_for_approval(gam_line_item_id="7000001")
            _auth_session(client, seeded.tenant_id)
            line_item_updates = gam.GetService("LineItemService").updateLineItems
            line_item_updates.assert_not_called()

            response = client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        assert response.status_code == 200, response.data

        sent = [(item["id"], item["status"]) for call in line_item_updates.call_args_list for item in call.args[0]]
        assert sent == [("7000001", "PAUSED")], f"Google Ad Manager was sent {sent}"
        assert _task_as_buyer(seeded.step_id, buyer).status == "completed"

    def test_approving_a_submitted_pause_from_the_media_buy_page_applies_it_too(self, client, factory_session):
        """The media buy detail page approves the same step through its own route."""
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)

        response = client.post(
            f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}/approve", data={"action": "approve"}
        )
        assert response.status_code == 302, response.data

        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        task = _task_as_buyer(seeded.step_id, buyer)
        assert (media_buy.is_paused, task.status) == (True, "completed")

    def test_approving_a_pause_of_a_buy_canceled_meanwhile_fails_the_task(self, client, factory_session):
        """An approved update the buy no longer accepts is reported to the seller and ends the task ``failed``."""
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)
        MediaBuyRepository(factory_session, seeded.tenant_id).update_status(
            seeded.media_buy_id, PersistedMediaBuyStatus.CANCELED
        )
        factory_session.commit()

        response = client.post(
            f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
            content_type="application/json",
            json={},
        )
        # The refusal's own status: INVALID_STATE is 410, and a business refusal is not a server fault.
        assert response.status_code == 410, response.data
        assert response.get_json()["success"] is False

        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert (media_buy.status, media_buy.is_paused) == ("canceled", False)
        assert _task_as_buyer(seeded.step_id, buyer).status == "failed"

    def test_rejecting_a_submitted_pause_leaves_the_buy_serving_and_rejects_the_task(self, client, factory_session):
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)

        response = client.post(
            f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/reject",
            content_type="application/json",
            json={"reason": "Not during the launch week"},
        )
        assert response.status_code == 200, response.data

        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert (media_buy.status, media_buy.is_paused) == ("active", False)

        task = _task_as_buyer(seeded.step_id, buyer)
        assert (task.status, task.message) == ("rejected", "Not during the launch week")

    def test_approving_a_completed_pause_a_second_time_is_refused(self, client, factory_session):
        """An approval is used once: a second one answers 409 and the task stays ``completed``."""
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)
        approve_url = f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve"
        assert client.post(approve_url, content_type="application/json", json={}).status_code == 200
        completed = _task_as_buyer(seeded.step_id, buyer)
        assert completed.status == "completed"

        second = client.post(approve_url, content_type="application/json", json={})

        assert second.status_code == 409, second.data
        again = _task_as_buyer(seeded.step_id, buyer)
        assert (again.status, again.result) == ("completed", completed.result)

    def test_approving_a_rejected_pause_is_refused_and_changes_nothing(self, client, factory_session):
        """Only a step that awaits the seller's approval can be approved."""
        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)
        step_url = f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}"
        rejected = client.post(f"{step_url}/reject", content_type="application/json", json={"reason": "No"})
        assert rejected.status_code == 200, rejected.data

        response = client.post(f"{step_url}/approve", content_type="application/json", json={})

        assert response.status_code == 409, response.data
        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert (media_buy.is_paused, _task_as_buyer(seeded.step_id, buyer).status) == (False, "rejected")

    def test_the_approved_update_writer_refuses_a_step_of_another_tenant(self, client, factory_session):
        """The writer resolves the step in its tenant first: another tenant's task is not touched."""
        from src.core.exceptions import AdCPTaskNotFoundError
        from src.core.tools.media_buy_update import execute_approved_media_buy_update

        seeded, buyer = _submit_pause_for_approval()
        other, _ = _submit_pause_for_approval()

        with pytest.raises(AdCPTaskNotFoundError):
            execute_approved_media_buy_update(seeded.step_id, other.tenant_id, approved_by="admin@other.example")

        assert _task_as_buyer(seeded.step_id, buyer).status == "input-required"

    @pytest.mark.parametrize("route", ["workflow step", "media buy page"])
    def test_approving_a_pause_of_a_buy_that_awaits_its_own_approval_does_not_create_the_buy(
        self, client, factory_session, route
    ):
        """The step decides what an approval applies: an update's step never books the buy.

        ``pending_approval`` is outside the SDK's state machine, so the tool accepts a pause
        of such a buy and parks it. Approving that step is not the seller approving the buy.
        """
        seeded, buyer = _submit_pause_for_approval(buy_status="pending_approval")
        _auth_session(client, seeded.tenant_id)

        with patch(ADAPTER_BOUNDARY) as adapter_boundary:
            if route == "workflow step":
                client.post(
                    f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                    content_type="application/json",
                    json={},
                )
            else:
                client.post(
                    f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}/approve", data={"action": "approve"}
                )

        adapter_boundary.assert_not_called()
        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        assert media_buy.status == "pending_approval", f"approving the pause moved the buy to {media_buy.status}"
        # What was approved is what is applied: the pause is recorded on the buy, which still
        # awaits its own approval, and the update's task ends.
        assert (media_buy.is_paused, _task_as_buyer(seeded.step_id, buyer).status) == (True, "completed")

    def test_approving_a_stored_request_that_no_longer_validates_is_a_typed_refusal(self, client, factory_session):
        """A stored request this version cannot read is the seller's defect: the admin is told so, and the task fails."""
        from src.core.exceptions import AdCPConfigurationError

        seeded, buyer = _submit_pause_for_approval()
        _auth_session(client, seeded.tenant_id)
        step = WorkflowRepository(factory_session, seeded.tenant_id).get_step_by_id(seeded.step_id)
        step.request_data = {**step.request_data, "paused": "not a boolean"}
        factory_session.commit()

        response = client.post(
            f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
            content_type="application/json",
            json={},
        )

        refusal = AdCPConfigurationError()
        assert response.status_code == refusal.status_code, response.data
        assert response.get_json() == {"success": False, "error": refusal.message}
        factory_session.expire_all()
        media_buy = MediaBuyRepository(factory_session, seeded.tenant_id).get_by_id(seeded.media_buy_id)
        task = _task_as_buyer(seeded.step_id, buyer)
        # A failed task's detail is its message (task-lifecycle.mdx), here the refusal's own.
        assert (media_buy.is_paused, task.status, task.message) == (False, "failed", refusal.message)

    @pytest.mark.parametrize("route", ["workflow step", "media buy page"])
    def test_approving_a_submitted_pause_records_who_approved_it(self, client, factory_session, route):
        """Both routes leave the approver on the step, through the one writer."""
        seeded, _ = _submit_pause_for_approval()
        login_as(client, tenant_id=seeded.tenant_id, email="approver@example.com")

        if route == "workflow step":
            client.post(
                f"/tenant/{seeded.tenant_id}/workflows/{seeded.context_id}/steps/{seeded.step_id}/approve",
                content_type="application/json",
                json={},
            )
        else:
            client.post(
                f"/tenant/{seeded.tenant_id}/media-buy/{seeded.media_buy_id}/approve", data={"action": "approve"}
            )

        factory_session.expire_all()
        step = WorkflowRepository(factory_session, seeded.tenant_id).get_step_by_id(seeded.step_id)
        # The first comment is the system's, from the submission.
        assert [comment["user"] for comment in step.comments] == ["system", "approver@example.com"], step.comments
