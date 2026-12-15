"""Workflow approval and review blueprint for Admin UI."""

import json
import logging

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import select

from src.admin.utils import (
    approve_media_buy_through_writer,
    approve_media_buy_update_through_writer,
    flash_media_buy_created,
    reject_workflow_step_once,
    require_tenant_access,
)
from src.admin.utils.audit_decorator import log_admin_action
from src.admin.utils.helpers import SANDBOX_BUY_APPROVED
from src.core.database.database_session import get_db_session
from src.core.database.models import Context
from src.core.database.repositories import MediaBuyRepository
from src.core.database.repositories.principal import PrincipalRepository
from src.core.database.repositories.workflow import AWAITING_APPROVAL_STATUSES, WorkflowRepository
from src.core.tools.media_buy_create import ApprovalOutcome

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
                    "request_data": step.request_data,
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

        # Parse request data
        request_data = step.request_data if step.request_data else {}

        # Format the data for display
        formatted_request = json.dumps(request_data, indent=2)

        return render_template(
            "workflow_review.html",
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            step=step,
            principal=principal,
            request_data=request_data,
            formatted_request=formatted_request,
        )


def _approve_media_buy_update_step(step_id: str, tenant_id: str, *, approved_by: str):
    """This route's JSON answer for the approval of a submitted ``update_media_buy`` step.

    A refusal answers with its own message and HTTP status: a business refusal is not a
    server fault.
    """
    refusal = approve_media_buy_update_through_writer(step_id, tenant_id, approved_by=approved_by)
    if refusal is not None:
        return jsonify({"success": False, "error": refusal.message}), refusal.status_code
    return jsonify({"success": True}), 200


@workflows_bp.route("/<tenant_id>/workflows/<workflow_id>/steps/<step_id>/approve", methods=["POST"])
@require_tenant_access()
@log_admin_action("approve_workflow_step")
def approve_workflow_step(tenant_id, workflow_id, step_id):
    """Approve a workflow step."""
    try:
        with get_db_session() as db:
            # Get and update the workflow step via repository (tenant-scoped)
            workflow_repo = WorkflowRepository(db, tenant_id)

            user_info = session.get("user", {})
            user_email = user_info.get("email", "system") if isinstance(user_info, dict) else str(user_info)

            step = workflow_repo.get_step_by_id(step_id)

            if not step:
                return jsonify({"error": "Workflow step not found"}), 404

            # The step decides what its approval applies, before the buy's status is read:
            # an update's step applies the update, also on a buy that awaits its own approval.
            if step.tool_name == "update_media_buy":
                return _approve_media_buy_update_step(step_id, tenant_id, approved_by=user_email)

            # An approval is used once: a step that ended, or that another request already
            # approved, is not moved back to ``approved``.
            if not workflow_repo.claim_for_decision(step_id, "approved"):
                return jsonify({"success": False, "error": "Workflow step is not awaiting approval"}), 409

            db.commit()

            # Check if this is a media buy creation workflow step
            mappings = workflow_repo.get_mappings_for_step(step_id)
            mapping = next((m for m in mappings if m.object_type == "media_buy"), None)

            logger.info(
                f"[APPROVAL] Checking for ObjectWorkflowMapping: step_id={step_id}, found={mapping is not None}"
            )
            if mapping:
                logger.info(
                    f"[APPROVAL] Found mapping: object_type={mapping.object_type}, object_id={mapping.object_id}"
                )

            if mapping:
                media_buy_id = mapping.object_id
                logger.info(f"[APPROVAL] Workflow step {step_id} approved for media buy {media_buy_id}")

                # Get the media buy
                media_buy_repo = MediaBuyRepository(db, tenant_id)
                media_buy = media_buy_repo.get_by_id(media_buy_id)

                logger.info(
                    f"[APPROVAL] Media buy lookup: found={media_buy is not None}, status={media_buy.status if media_buy else 'N/A'}"
                )

                if media_buy and media_buy.status == "pending_approval":
                    # Read before the writer runs, as the other reads of this route are.
                    is_sandbox = media_buy_id in media_buy_repo.sandbox_media_buy_ids([media_buy_id])
                    approval = approve_media_buy_through_writer(media_buy_id, tenant_id, approved_by=user_email)

                    if approval.outcome is ApprovalOutcome.HELD_PENDING_CREATIVES:
                        return jsonify({"success": True}), 200

                    if not approval.ok:
                        return jsonify({"success": False, "error": approval.error_msg}), 500

                    logger.info(f"[APPROVAL] Media buy {media_buy_id} successfully created in adapter")
                    flash_media_buy_created(
                        approval,
                        SANDBOX_BUY_APPROVED
                        if is_sandbox
                        else "Workflow step approved and media buy created successfully",
                    )
                else:
                    logger.warning(
                        f"[APPROVAL] Media buy not executed: media_buy={media_buy is not None}, status={media_buy.status if media_buy else 'N/A'}"
                    )
                    flash("Workflow step approved successfully", "success")
            else:
                flash("Workflow step approved successfully", "success")

            return jsonify({"success": True}), 200

    except Exception as e:
        logger.error(f"Error approving workflow step {step_id}: {e}", exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@workflows_bp.route("/<tenant_id>/workflows/<workflow_id>/steps/<step_id>/reject", methods=["POST"])
@require_tenant_access()
@log_admin_action("reject_workflow_step")
def reject_workflow_step(tenant_id, workflow_id, step_id):
    """Reject a workflow step with a reason."""
    try:
        data = request.get_json() or {}
        reason = data.get("reason", "No reason provided")

        with get_db_session() as db:
            # Get and update the workflow step via repository (tenant-scoped)
            workflow_repo = WorkflowRepository(db, tenant_id)

            user_info = session.get("user", {})
            user_email = user_info.get("email", "system") if isinstance(user_info, dict) else str(user_info)

            if not workflow_repo.get_step_by_id(step_id):
                return jsonify({"error": "Workflow step not found"}), 404

            # A decision is taken once: a step that ended, or whose approval is being
            # applied, is not moved to ``rejected``.
            if not reject_workflow_step_once(workflow_repo, step_id, rejected_by=user_email, reason=reason):
                return jsonify({"success": False, "error": "Workflow step is not awaiting approval"}), 409

            db.commit()

            flash("Workflow step rejected", "info")
            return jsonify({"success": True}), 200

    except Exception as e:
        logger.error(f"Error rejecting workflow step {step_id}: {e}", exc_info=True)
        return jsonify({"error": "Internal server error"}), 500
