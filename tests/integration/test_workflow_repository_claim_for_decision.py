"""Integration tests for ``WorkflowRepository.claim_for_decision``.

The repository contract behind the seller's decision on a waiting step: one conditional
UPDATE moves a step that awaits approval to ``approved`` or ``rejected``, once, within the
repository's tenant. The admin routes grade the outcome through HTTP
(``tests/admin/test_workflows_blueprint.py``), but two parts of the WHERE clause decide
nothing there: the routes resolve the step in the tenant before they claim it, and one
test client cannot hold two transactions open. Only a row-level test can pin them.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from src.core.database.database_session import get_engine
from src.core.database.models import WorkflowStep
from src.core.database.repositories.workflow import WorkflowRepository
from tests.factories import ContextFactory, PrincipalFactory, TenantFactory, WorkflowStepFactory
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _step(tenant_id: str, *, status: str = "requires_approval") -> WorkflowStep:
    principal = PrincipalFactory(tenant=TenantFactory(tenant_id=tenant_id))
    return WorkflowStepFactory(context=ContextFactory(principal=principal), status=status)


def _stored(session: Session, step_id: str) -> tuple[str, str | None]:
    """The step's status and error message as the database has them now."""
    session.expire_all()
    step = session.get(WorkflowStep, step_id)
    assert step is not None
    return step.status, step.error_message


class TestClaimForDecision:
    @pytest.mark.parametrize("waiting", ["requires_approval", "pending_approval"])
    @pytest.mark.parametrize("decision", ["approved", "rejected"])
    def test_a_waiting_step_takes_the_decision(self, integration_db, waiting, decision):
        with BareIntegrationEnv() as env:
            step = _step("claim_t1", status=waiting)
            session = env.get_session()

            claimed = WorkflowRepository(session, "claim_t1").claim_for_decision(step.step_id, decision)
            session.commit()

            assert claimed is True
            assert _stored(session, step.step_id) == (decision, None)

    def test_a_rejection_stores_its_reason(self, integration_db):
        with BareIntegrationEnv() as env:
            step = _step("claim_t2")
            session = env.get_session()

            claimed = WorkflowRepository(session, "claim_t2").claim_for_decision(
                step.step_id, "rejected", error_message="Not this week"
            )
            session.commit()

            assert claimed is True
            assert _stored(session, step.step_id) == ("rejected", "Not this week")

    @pytest.mark.parametrize("decided", ["approved", "rejected", "completed", "failed", "in_progress"])
    @pytest.mark.parametrize("decision", ["approved", "rejected"])
    def test_a_step_that_does_not_wait_is_left_as_it_is(self, integration_db, decided, decision):
        with BareIntegrationEnv() as env:
            step = _step("claim_t3", status=decided)
            session = env.get_session()

            claimed = WorkflowRepository(session, "claim_t3").claim_for_decision(
                step.step_id, decision, error_message="too late"
            )
            session.commit()

            assert claimed is False
            assert _stored(session, step.step_id) == (decided, None)

    @pytest.mark.parametrize("decision", ["approved", "rejected"])
    def test_another_tenants_repository_claims_nothing(self, integration_db, decision):
        """The tenant is part of the UPDATE itself, not only of the read before it."""
        with BareIntegrationEnv() as env:
            step = _step("claim_owner")
            TenantFactory(tenant_id="claim_other")
            session = env.get_session()

            claimed = WorkflowRepository(session, "claim_other").claim_for_decision(
                step.step_id, decision, error_message="not yours"
            )
            session.commit()

            assert claimed is False
            assert _stored(session, step.step_id) == ("requires_approval", None)

    def test_a_missing_step_claims_nothing(self, integration_db):
        with BareIntegrationEnv() as env:
            TenantFactory(tenant_id="claim_t4")
            session = env.get_session()

            assert WorkflowRepository(session, "claim_t4").claim_for_decision("step_missing", "approved") is False

    @pytest.mark.parametrize(
        ("first", "second"),
        [("approved", "approved"), ("approved", "rejected"), ("rejected", "approved"), ("rejected", "rejected")],
    )
    def test_of_two_sessions_that_both_saw_the_step_waiting_only_the_first_claims_it(
        self, integration_db, first, second
    ):
        """The claim does not trust what its session read: the UPDATE checks the row again.

        Both sessions read ``requires_approval``. The first claims and commits. The second
        still holds the step it read, in the status it read, and its claim matches nothing.
        """
        with BareIntegrationEnv() as env:
            step = _step("claim_race")
            env.get_session()
            step_id = step.step_id

            with Session(bind=get_engine()) as winner, Session(bind=get_engine()) as loser:
                winner_repository = WorkflowRepository(winner, "claim_race")
                loser_repository = WorkflowRepository(loser, "claim_race")
                seen_by_winner = winner_repository.get_by_step_id_or_raise(step_id)
                seen_by_loser = loser_repository.get_by_step_id_or_raise(step_id)
                assert (seen_by_winner.status, seen_by_loser.status) == ("requires_approval", "requires_approval")

                assert winner_repository.claim_for_decision(step_id, first) is True
                winner.commit()

                assert loser_repository.claim_for_decision(step_id, second, error_message="lost") is False
                loser.commit()

                assert _stored(winner, step_id) == (first, None)
