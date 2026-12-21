"""Workflow approval and review blueprint for Admin UI."""

import json
import logging

from flask import Blueprint, flash, jsonify, redirect, render_template, session, url_for
from sqlalchemy import select

from src.admin.form_validation import json_object_body
from src.admin.utils import (
    StepNotAwaitingApproval,
    approval_refusal,
    approve_media_buy_through_writer,
    approve_media_buy_update_through_writer,
    flash_media_buy_created,
    reject_workflow_step_once,
    require_tenant_access,
)
from src.admin.utils.audit_decorator import log_admin_action
from src.admin.utils.helpers import SANDBOX_BUY_APPROVED, json_failure
from src.core.database.database_session import get_db_session
from src.core.database.models import Context
from src.core.database.repositories import MediaBuyRepository
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.uow import MediaBuyUoW, WorkflowUoW
from src.core.database.repositories.workflow import AWAITING_APPROVAL_STATUSES, WorkflowRepository
from src.core.tools.media_buy_create import ApprovalOutcome
from src.core.webhooks.write_only import scrub_webhook_secrets

logger = logging.getLogger(__name__)

workflows_bp = Blueprint("workflows", __name__)


@workflows_bp.route("/<tenant_id>/workflows")
@require_tenant_access()
def list_workflows(tenant_id, **kwargs):
    """List all workflows and pending approvals."""
    from src.core.database.models import AuditLog, Tenant

    with get_db_session() as db:
        # Get tenant
        tenant = db.scalars(select(Tenant).filter_by(tenant_id=tenant_id)).first()
        if not tenant:
            return "Tenant not found", 404

        # Get all workflow steps via repository (tenant-scoped)
        workflow_repo = WorkflowRepository(db, tenant_id)
        all_steps = workflow_repo.get_all_steps()

        # Steps that await the seller's decision, in either spelling of that status
        pending_steps = [s for s in all_steps if s.status in AWAITING_APPROVAL_STATUSES]

        # Get media buys for context
        media_buy_repo = MediaBuyRepository(db, tenant_id)
        media_buys = media_buy_repo.list_all_ordered_by_created()
        sandbox_buy_ids = media_buy_repo.sandbox_media_buy_ids([mb.media_buy_id for mb in media_buys])

        # Build summary stats
        summary = {
            "active_buys": len([mb for mb in media_buys if mb.status == "active"]),
            "pending_tasks": len(pending_steps),
            "completed_today": 0,  # TODO: Calculate from workflow history
            "total_spend": sum(mb.budget or 0 for mb in media_buys if mb.status == "active"),
        }

        # Format all workflow steps for display in tasks tab
        workflows_list = []
        for step in all_steps:
            context = db.scalars(select(Context).filter_by(context_id=step.context_id)).first()
            principal = None
            if context and context.principal_id:
                principal = PrincipalRepository(db, tenant_id).get(context.principal_id)

            workflows_list.append(
                {
                    "step_id": step.step_id,
                    "context_id": step.context_id,
                    "step_type": step.step_type,
                    "tool_name": step.tool_name,
                    "status": step.status,
                    "created_at": step.created_at,
                    "completed_at": step.completed_at,
                    "principal_name": principal.name if principal else "Unknown",
                    "assigned_to": step.assigned_to,
                    "error_message": step.error_message,
                }
            )

        # Get recent audit logs
        stmt = select(AuditLog).filter(AuditLog.tenant_id == tenant_id).order_by(AuditLog.timestamp.desc()).limit(100)
        audit_logs = db.scalars(stmt).all()

        logger.info(f"[workflows] Querying audit logs for tenant_id={tenant_id}")
        logger.info(f"[workflows] Found {len(audit_logs)} audit logs")
        if audit_logs:
            logger.info(
                f"[workflows] Latest audit log: operation={audit_logs[0].operation}, success={audit_logs[0].success}, timestamp={audit_logs[0].timestamp}"
            )
        else:
            all_logs_stmt = select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(5)
            all_logs = db.scalars(all_logs_stmt).all()
            logger.warning(
                f"[workflows] No audit logs for tenant {tenant_id}, but found {len(all_logs)} logs total in database"
            )
            if all_logs:
                logger.warning(f"[workflows] Sample log tenant_ids: {[log.tenant_id for log in all_logs]}")

        return render_template(
            "workflows.html",
            tenant=tenant,
            tenant_id=tenant_id,
            summary=summary,
            workflows=workflows_list,
            media_buys=media_buys,
            sandbox_buy_ids=sandbox_buy_ids,
            tasks=workflows_list,
            audit_logs=audit_logs,
        )


@workflows_bp.route("/<tenant_id>/workflows/<workflow_id>/steps/<step_id>/review")
@require_tenant_access()
def review_workflow_step(tenant_id, workflow_id, step_id):
    """Show detailed review page for a workflow step requiring approval."""
    with get_db_session() as db:
        # Get the workflow step via repository (tenant-scoped)
        workflow_repo = WorkflowRepository(db, tenant_id)
        step = workflow_repo.get_step_by_id(step_id)

        if not step:
            flash("Workflow step not found", "error")
            return redirect(url_for("tenants.dashboard", tenant_id=tenant_id))

        # Get the context for tenant/principal info
        context = db.scalars(select(Context).filter_by(context_id=step.context_id)).first()

        # Get principal info
        principal = None
        if context and context.principal_id:
            principal = PrincipalRepository(db, tenant_id).get(context.principal_id)

        # The stored documents keep the buyer's webhook secrets, because delivery reads
        # them back from the step; the page shows copies without them (GHSA-2968-2px9-6rjm).
        formatted_request = json.dumps(scrub_webhook_secrets(step.request_data or {}), indent=2)

        return render_template(
            "workflow_review.html",
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            step=step,
            principal=principal,
            formatted_request=formatted_request,
            response_data=scrub_webhook_secrets(step.response_data),
        )


def _approve_media_buy_update_step(step_id: str, tenant_id: str, *, approved_by: str):
    """This route's JSON answer for the approval of a submitted ``update_media_buy`` step.

    A refusal answers with its own message and HTTP status: a business refusal is not a
    server fault.
    """
    refusal = approve_media_buy_update_through_writer(step_id, tenant_id, approved_by=approved_by)
    if refusal is not None:
        return json_failure(refusal.message, refusal.status_code)
    return jsonify({"success": True}), 200


@workflows_bp.route("/<tenant_id>/workflows/<workflow_id>/steps/<step_id>/approve", methods=["POST"])
@require_tenant_access()
@log_admin_action("approve_workflow_step")
def approve_workflow_step(tenant_id, workflow_id, step_id):
    """Approve a workflow step."""
    user_info = session.get("user", {})
    user_email = user_info.get("email", "system") if isinstance(user_info, dict) else str(user_info)

    # The step's approval commits when this unit closes, before the media buy's approval opens a
    # unit of its own: opened inside this one, it would run on this unit's session and close it.
    with WorkflowUoW(tenant_id) as uow:
        assert uow.workflows is not None
        step = uow.workflows.require(uow.workflows.get_step_by_id, step_id)

        # The step decides what its approval applies, before the buy's status is read:
        # an update's step applies the update, also on a buy that awaits its own approval.
        # Its writer claims the step itself, in units of its own, so it runs after this one.
        applies_update = step.tool_name == "update_media_buy"

        media_buy_id = None
        media_buy_status = None
        is_sandbox = False
        if not applies_update:
            # An approval is used once: a step that ended, or that another request already
            # approved, is not moved back to ``approved``.
            if not uow.workflows.claim_for_decision(step_id, "approved"):
                raise StepNotAwaitingApproval(f"approve: workflow step {step_id}")

            # Check if this is a media buy creation workflow step
            media_buy_id = next(
                (m.object_id for m in uow.workflows.get_mappings_for_step(step_id) if m.object_type == "media_buy"),
                None,
            )
            if media_buy_id:
                media_buys = uow.join(MediaBuyUoW).media_buys
                assert media_buys is not None
                media_buy = media_buys.get_by_id(media_buy_id)
                media_buy_status = media_buy.status if media_buy else None
                # Read before the writer runs, as the other reads of this route are.
                is_sandbox = media_buy_id in media_buys.sandbox_media_buy_ids([media_buy_id])

    if applies_update:
        return _approve_media_buy_update_step(step_id, tenant_id, approved_by=user_email)

    logger.info(f"[APPROVAL] Checking for ObjectWorkflowMapping: step_id={step_id}, found={media_buy_id is not None}")

    if media_buy_id:
        logger.info(f"[APPROVAL] Workflow step {step_id} approved for media buy {media_buy_id}")
        logger.info(f"[APPROVAL] Media buy lookup: status={media_buy_status or 'N/A'}")

        if media_buy_status == "pending_approval":
            approval = approve_media_buy_through_writer(media_buy_id, tenant_id, approved_by=user_email)

            if approval.outcome is ApprovalOutcome.HELD_PENDING_CREATIVES:
                return jsonify({"success": True}), 200

            if not approval.ok and approval.error is not None:
                # A failed approval always carries its error (ApprovalResult.failed); the check
                # narrows the type. The typed error decides the refusal's class and status, and
                # its lines are the refusal's details; the admin error handler writes the answer.
                # Its cause stays in internal_detail.
                raise approval_refusal(media_buy_id, approval.error)

            logger.info(f"[APPROVAL] Media buy {media_buy_id} successfully created in adapter")
            flash_media_buy_created(
                approval,
                SANDBOX_BUY_APPROVED if is_sandbox else "Workflow step approved and media buy created successfully",
            )
        else:
            logger.warning(f"[APPROVAL] Media buy not executed: status={media_buy_status or 'N/A'}")
            flash("Workflow step approved successfully", "success")
    else:
        flash("Workflow step approved successfully", "success")

    return jsonify({"success": True}), 200


@workflows_bp.route("/<tenant_id>/workflows/<workflow_id>/steps/<step_id>/reject", methods=["POST"])
@require_tenant_access()
@log_admin_action("reject_workflow_step")
def reject_workflow_step(tenant_id, workflow_id, step_id):
    """Reject a workflow step with a reason."""
    data = json_object_body()
    reason = data.get("reason", "No reason provided")

    with get_db_session() as db:
        # Get and update the workflow step via repository (tenant-scoped)
        workflow_repo = WorkflowRepository(db, tenant_id)

        user_info = session.get("user", {})
        user_email = user_info.get("email", "system") if isinstance(user_info, dict) else str(user_info)

        workflow_repo.require(workflow_repo.get_step_by_id, step_id)

        # A decision is taken once: a step that ended, or whose approval is being
        # applied, is not moved to ``rejected``.
        if not reject_workflow_step_once(workflow_repo, step_id, rejected_by=user_email, reason=reason):
            raise StepNotAwaitingApproval(f"reject: workflow step {step_id}")

        db.commit()

        flash("Workflow step rejected", "info")
        return jsonify({"success": True}), 200
