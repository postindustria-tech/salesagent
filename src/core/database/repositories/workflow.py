"""Workflow repository — tenant-scoped data access for workflow step tables.

Covers three ORM models:
- WorkflowStep: individual steps/tasks in a workflow
- ObjectWorkflowMapping: maps workflow steps to business objects
- Context (DBContext): conversation tracker for async operations

Core invariant: every query includes tenant_id in the WHERE clause (via Context join).
The tenant_id is set at construction time and injected into all queries automatically.

Write methods add objects to the session but never commit — the caller (or UoW)
handles commit/rollback at the boundary.

"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from typing import cast as type_cast

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, SQLColumnExpression, and_, case, func, literal, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, contains_eager

from src.core.database.jsonb_append import jsonb_list_append
from src.core.database.models import Context as DBContext
from src.core.database.models import Creative, ObjectWorkflowMapping, Principal, WorkflowStep
from src.core.database.repositories.base import Repository
from src.core.errors.details import EntityRefDetails
from src.core.operator_errors import WorkflowStepNotFound


def build_context(
    session: Session,
    *,
    tenant_id: str,
    principal_id: str,
    initial_conversation: list[dict[str, Any]] | None = None,
) -> DBContext:
    """Construct a :class:`Context` row and add it to ``session``.

    The single construction site for a context row. Does NOT commit — the
    caller (a repository delegate, or ``ContextManager`` which keeps its own
    commit/refresh/expunge behaviour) owns the transaction boundary.

    issue: #2002
    """
    context = DBContext(
        context_id=f"ctx_{uuid.uuid4().hex[:12]}",
        tenant_id=tenant_id,
        principal_id=principal_id,
        conversation_history=initial_conversation or [],
        last_activity_at=datetime.now(UTC),
    )
    session.add(context)
    return context


def build_workflow_step(
    session: Session,
    *,
    context_id: str,
    step_type: str,
    owner: str,
    status: str = "pending",
    tool_name: str | None = None,
    request_data: dict[str, Any] | Any | None = None,
    response_data: dict[str, Any] | None = None,
    assigned_to: str | None = None,
    error_message: str | None = None,
    transaction_details: dict[str, Any] | None = None,
    object_mappings: list[dict[str, str]] | None = None,
    initial_comment: str | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> WorkflowStep:
    """Construct a :class:`WorkflowStep` (+ any mappings) and add to ``session``.

    The single construction site for a workflow step row: the Pydantic
    boundary serialization, the ``request_metadata`` merge, the comments
    seeding and the ``completed_at`` rule all live here so that
    ``ContextManager`` and the repository cannot drift apart.

    ``step_id`` is generated here and returned on the instance, so a caller
    can pass it to :meth:`WorkflowRepository.add_mapping` with no read-back
    (a read-back would force a flush the caller may not want yet).

    Does NOT commit.

    issue: #2002
    """
    # Serialize Pydantic models at the DB boundary.
    if isinstance(request_data, BaseModel):
        request_data = request_data.model_dump(mode="json")
    if request_metadata and request_data is not None:
        request_data.update(request_metadata)

    comments: list[dict[str, Any]] = []
    if initial_comment:
        comments.append({"user": "system", "timestamp": datetime.now(UTC).isoformat(), "text": initial_comment})

    step = WorkflowStep(
        step_id=f"step_{uuid.uuid4().hex[:12]}",
        context_id=context_id,
        step_type=step_type,
        owner=owner,
        status=status,
        tool_name=tool_name,
        request_data=request_data if request_data is not None else {},
        response_data=response_data if response_data is not None else {},
        assigned_to=assigned_to,
        error_message=error_message,
        transaction_details=transaction_details if transaction_details is not None else {},
        comments=comments,
        created_at=datetime.now(UTC),
    )
    if status == "completed":
        step.completed_at = datetime.now(UTC)

    session.add(step)

    if object_mappings:
        for mapping in object_mappings:
            session.add(
                ObjectWorkflowMapping(
                    object_type=mapping["object_type"],
                    object_id=mapping["object_id"],
                    step_id=step.step_id,
                    action=mapping.get("action", step_type),
                    created_at=datetime.now(UTC),
                )
            )

    return step


def append_step_comment(
    session: Session,
    step_id: str,
    *,
    user: str,
    text: str,
    tenant_id: str | None = None,
) -> int:
    """Atomically append a CommentModel-shaped comment to ``WorkflowStep.comments``.

    Single-statement JSONB append: concurrent comments serialize on the row
    lock instead of erasing each other (the old whole-list read-modify-write
    lost updates — salesagent-pgqs). The comment carries the canonical
    ``user``/``timestamp``/``text`` shape from ``CommentModel``
    (src/core/json_validators.py).

    ``tenant_id`` scopes the update through the Context join (DBContext) when
    the caller acts on behalf of a tenant; ``None`` is for trusted internal
    callers that hold a bare step_id. Returns the number of rows updated
    (0 = step missing, or not in this tenant).
    """
    elem = func.jsonb_build_object(
        "user",
        literal(user),
        "timestamp",
        literal(datetime.now(UTC).isoformat()),
        "text",
        literal(text),
    )
    stmt = (
        update(WorkflowStep)
        .where(WorkflowStep.step_id == step_id)
        .values(comments=jsonb_list_append(WorkflowStep.comments, elem))
        .execution_options(synchronize_session=False)
    )
    if tenant_id is not None:
        stmt = stmt.where(
            WorkflowStep.context_id.in_(select(DBContext.context_id).where(DBContext.tenant_id == tenant_id))
        )
    return type_cast("CursorResult[Any]", session.execute(stmt)).rowcount


@dataclass(frozen=True)
class StepOrder:
    """How :meth:`WorkflowRepository.list_by_tenant` orders steps.

    ``labels`` orders a categorical column by the label each stored value carries instead of
    by the stored value itself, and a value with no label sorts as ``unlabelled``. That is how
    a caller speaking another vocabulary (list_tasks speaks the AdCP task status and task
    type) gets rows in ITS order while this repository keeps knowing only what it stores.

    ``updated_at`` is ``completed_at`` when the step finished, else ``created_at``: the step
    table has no update column, and this is the same instant list_tasks reports.
    Ties break on ``step_id`` so a page boundary is stable.
    """

    column: Literal["created_at", "updated_at", "status", "tool_name"] = "created_at"
    descending: bool = True
    labels: Mapping[str, str] | None = None
    unlabelled: str = ""

    def clauses(self) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
        columns: dict[str, SQLColumnExpression[Any]] = {
            "created_at": WorkflowStep.created_at,
            "updated_at": func.coalesce(WorkflowStep.completed_at, WorkflowStep.created_at),
            "status": WorkflowStep.status,
            "tool_name": WorkflowStep.tool_name,
        }
        key = columns[self.column]
        if self.labels is not None:
            key = case(dict(self.labels), value=key, else_=self.unlabelled)
        return (key.desc() if self.descending else key.asc()), WorkflowStep.step_id.asc()


_NEWEST_FIRST = StepOrder()

#: The statuses a step ends in. Every other stored status is an open step, and that
#: includes ``approved``: the approval is claimed (``claim_for_decision``) BEFORE the
#: approved operation runs, by the admin's approve route for a create step and by the
#: update writer for an ``update_media_buy`` step. So the writer that ends the step finds
#: it in that status and must still be able to close it.
_ENDED_STEP_STATUSES = ("completed", "failed", "rejected")

#: The statuses a step waits for the seller's approval in. The tools write
#: ``requires_approval``; ``pending_approval`` is the older spelling the admin's approve
#: routes have always accepted beside it.
AWAITING_APPROVAL_STATUSES = ("requires_approval", "pending_approval")

#: The statuses a buyer may close its own step from with ``complete_task``. A step that
#: awaits approval is not among them: the seller decides it.
BUYER_COMPLETABLE_STATUSES = ("pending", "in_progress")


def _is_pending_policy_review() -> ColumnElement[bool]:
    """A ``policy_review`` step still ``pending``: a step of the policy page's queue."""
    return and_(WorkflowStep.step_type == "policy_review", WorkflowStep.status == "pending")


def _names_a_creative_in_review(tenant_id: str) -> ColumnElement[bool]:
    """The step names a creative of its OWN requester that is still ``pending_review``.

    For a statement that selects ``WorkflowStep`` joined to its ``DBContext``: both are
    correlated here. A creative is identified by (creative id, tenant, principal) and the
    buyer chooses the id, so two buyers of one tenant may use the same one. The step's
    requester is therefore part of the match. That is the step's own principal, not the
    caller's: the statement stays as wide as the tenant.
    """
    return (
        select(ObjectWorkflowMapping.id)
        .join(
            Creative,
            and_(
                Creative.creative_id == ObjectWorkflowMapping.object_id,
                Creative.tenant_id == tenant_id,
                Creative.principal_id == DBContext.principal_id,
            ),
        )
        .where(
            ObjectWorkflowMapping.step_id == WorkflowStep.step_id,
            ObjectWorkflowMapping.object_type == "creative",
            Creative.status == "pending_review",
        )
        .exists()
    )


class WorkflowRepository(Repository):
    """Tenant-scoped data access for WorkflowStep and ObjectWorkflowMapping.

    All queries filter by tenant_id (via Context join) automatically. Write
    methods modify the session but never commit — the Unit of Work handles that.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = WorkflowStepNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        return self._tenant_id

    # ------------------------------------------------------------------
    # WorkflowStep reads
    # ------------------------------------------------------------------

    def append_comment(self, step_id: str, *, user: str, text: str) -> int:
        """Atomically append a comment to a step within the tenant.

        Delegates to :func:`append_step_comment` with this repository's tenant
        scope (Context join via DBContext). Returns rows updated.
        """
        return append_step_comment(self._session, step_id, user=user, text=text, tenant_id=self._tenant_id)

    def get_by_step_id(self, step_id: str, principal_id: str | None = None) -> WorkflowStep | None:
        """Get a workflow step by its ID within the tenant, optionally within a principal.

        ``principal_id`` narrows the lookup to the tasks that principal owns. It is OPTIONAL
        rather than required because the two internal callers must NOT be narrowed: the
        ``get_step_by_id`` alias serves admin/service callers acting as the publisher, and
        ``update_step_status`` is the system completing a task it does not own. Defaulting to
        None leaves both exactly as they were.

        The BUYER-facing path passes it, and must:
        protocol/get-task-status-status-request.json (AdCP) says "Sellers MUST return
        REFERENCE_NOT_FOUND for a task_id that exists only under a different account or
        principal", and the get_products_async storyboard grades it
        (step get_products_task_status_wrong_account, "Sellers MUST NOT reveal whether the
        task exists under another account or principal"). Tenant scoping alone let any
        authenticated principal read another principal's task in the same tenant, including
        its request_data and response_data (salesagent-prkv.85).
        """
        conditions = [
            WorkflowStep.step_id == step_id,
            DBContext.tenant_id == self._tenant_id,
        ]
        if principal_id is not None:
            conditions.append(DBContext.principal_id == principal_id)
        return self._session.scalars(select(WorkflowStep).join(DBContext).where(*conditions)).first()

    def get_by_step_id_or_raise(self, step_id: str, principal_id: str | None = None) -> WorkflowStep:
        """Get a workflow step by ID or raise ``AdCPTaskNotFoundError``.

        Collapses the task fetch-and-raise guard shared by get_task_status/complete_task.
        No ``context`` parameter by design: those tools carry the FastMCP transport
        ``Context``, not an AdCP ``ContextObject``, so the task not-found envelope
        stays context-less rather than echoing a transport object into a repository.

        ``principal_id`` narrows the lookup (see :meth:`get_by_step_id`). The error it
        raises is already the one the spec asks for -- AdCPTaskNotFoundError emits
        REFERENCE_NOT_FOUND -- and it is identical whether the task is absent or owned by
        someone else, which is what "MUST NOT reveal whether the task exists under another
        account or principal" requires.
        """
        step = self.get_by_step_id(step_id, principal_id=principal_id)
        if step is None:
            from src.core.exceptions import AdCPTaskNotFoundError

            raise AdCPTaskNotFoundError(details=EntityRefDetails(step_id=step_id))
        return step

    def list_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
        principal_id: str | None = None,
        order: StepOrder = _NEWEST_FIRST,
    ) -> list[WorkflowStep]:
        """List workflow steps for the tenant, with optional filters.

        Args:
            statuses: Keep steps whose stored status is one of these. An EMPTY collection
                matches nothing, which is the answer to a filter naming only values this
                seller never stores; ``None`` is "not filtered".
            tool_names: Keep steps whose ``tool_name`` is one of these; same empty rule.
            step_ids: Keep steps with one of these ids; same empty rule.
            object_type: Filter by associated object type (e.g., "media_buy").
            object_id: Filter by specific object ID (requires object_type).
            offset: Number of steps to skip.
            limit: Maximum number of steps to return.
            principal_id: Narrow to one principal's tasks. The BUYER-facing caller
                (list_tasks) passes it; the publisher-facing admin views do not, which is
                why it is optional. See :meth:`get_by_step_id` for the obligation.
            order: The ordering; newest first by default.
        """
        stmt = self._filtered_steps(
            statuses=statuses,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
        )
        stmt = stmt.order_by(*order.clauses()).offset(offset).limit(limit)
        return list(self._session.scalars(stmt).all())

    def count_by_tenant(
        self,
        *,
        statuses: Collection[str] | None = None,
        tool_names: Collection[str] | None = None,
        step_ids: Collection[str] | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        principal_id: str | None = None,
    ) -> int:
        """Count workflow steps matching the given filters.

        Uses the same filter logic as list_by_tenant but returns only the count. The two
        MUST be narrowed together: a count over the tenant beside a page scoped to one
        principal reports how many tasks the OTHER principals have, which is the same
        disclosure by arithmetic. One statement builder serves both, so they cannot drift.
        """
        stmt = self._filtered_steps(
            statuses=statuses,
            tool_names=tool_names,
            step_ids=step_ids,
            object_type=object_type,
            object_id=object_id,
            principal_id=principal_id,
        )
        result = self._session.scalar(select(func.count()).select_from(stmt.subquery()))
        return result or 0

    def _filtered_steps(
        self,
        *,
        statuses: Collection[str] | None,
        tool_names: Collection[str] | None,
        step_ids: Collection[str] | None,
        object_type: str | None,
        object_id: str | None,
        principal_id: str | None,
    ) -> Select[tuple[WorkflowStep]]:
        """The tenant-scoped step selection both :meth:`list_by_tenant` and :meth:`count_by_tenant` read."""
        stmt = select(WorkflowStep).join(DBContext).where(DBContext.tenant_id == self._tenant_id)

        if principal_id is not None:
            stmt = stmt.where(DBContext.principal_id == principal_id)
        if statuses is not None:
            stmt = stmt.where(WorkflowStep.status.in_(list(statuses)))
        if tool_names is not None:
            stmt = stmt.where(WorkflowStep.tool_name.in_(list(tool_names)))
        if step_ids is not None:
            stmt = stmt.where(WorkflowStep.step_id.in_(list(step_ids)))

        if object_type and object_id:
            stmt = stmt.join(ObjectWorkflowMapping).where(
                ObjectWorkflowMapping.object_type == object_type,
                ObjectWorkflowMapping.object_id == object_id,
            )
        elif object_type:
            stmt = stmt.join(ObjectWorkflowMapping).where(
                ObjectWorkflowMapping.object_type == object_type,
            )
        return stmt

    # ------------------------------------------------------------------
    # ObjectWorkflowMapping reads
    # ------------------------------------------------------------------

    def get_latest_mapping_for_object(self, object_type: str, object_id: str) -> ObjectWorkflowMapping | None:
        """Get the most recent workflow mapping for a specific object within the tenant."""
        return self._session.scalars(
            select(ObjectWorkflowMapping)
            .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
            .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
            .where(
                ObjectWorkflowMapping.object_type == object_type,
                ObjectWorkflowMapping.object_id == object_id,
                DBContext.tenant_id == self._tenant_id,
            )
            .order_by(ObjectWorkflowMapping.created_at.desc())
        ).first()

    def get_step_by_id(self, step_id: str) -> WorkflowStep | None:
        """Alias of :meth:`get_by_step_id` (identical tenant-scoped lookup).

        Retained for the admin/service callers that use this name; delegates so
        the query lives in exactly one place.
        """
        return self.get_by_step_id(step_id)

    def get_mappings_for_step(self, step_id: str) -> list[ObjectWorkflowMapping]:
        """Get all object mappings for a workflow step within the tenant."""
        return list(
            self._session.scalars(
                select(ObjectWorkflowMapping)
                .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
                .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
                .where(
                    ObjectWorkflowMapping.step_id == step_id,
                    DBContext.tenant_id == self._tenant_id,
                )
            ).all()
        )

    def get_all_steps(self, *, limit: int | None = None) -> list[WorkflowStep]:
        """Get all workflow steps for this tenant, newest first."""
        stmt = (
            select(WorkflowStep)
            .join(DBContext)
            .where(DBContext.tenant_id == self._tenant_id)
            .order_by(WorkflowStep.created_at.desc())
        )
        if limit:
            stmt = stmt.limit(limit)
        return list(self._session.scalars(stmt).all())

    # ------------------------------------------------------------------
    # The pending policy review queue (admin policy page)
    # ------------------------------------------------------------------

    def _pending_policy_reviews(self) -> Select[tuple[WorkflowStep]]:
        """The one definition of the queue: this tenant's ``policy_review`` steps still ``pending``.

        The policy page lists exactly these and the review route settles exactly these, so
        media buy, creative and ad server steps (each with its own decision route) stay out.
        """
        return (
            select(WorkflowStep)
            .join(DBContext)
            .where(DBContext.tenant_id == self._tenant_id, _is_pending_policy_review())
        )

    def list_pending_policy_reviews(self) -> list[WorkflowStep]:
        """The queue, newest first."""
        return list(self._session.scalars(self._pending_policy_reviews().order_by(WorkflowStep.created_at.desc())))

    def get_pending_policy_review(self, step_id: str) -> WorkflowStep | None:
        """Step *step_id* if it is in the queue, else None."""
        return self._session.scalars(self._pending_policy_reviews().where(WorkflowStep.step_id == step_id)).first()

    def settle_pending_policy_review(self, step_id: str, *, approved: bool, notes: str) -> bool:
        """Approve or reject step *step_id* if it is still in the queue; True if this call settled it.

        One conditional UPDATE, so of two reviewers deciding the same step only the first
        changes it; the second matches no row and gets False.
        """
        in_queue = self._pending_policy_reviews().where(WorkflowStep.step_id == step_id)
        stmt = (
            update(WorkflowStep)
            .where(WorkflowStep.step_id.in_(in_queue.with_only_columns(WorkflowStep.step_id)))
            .values(
                status="completed" if approved else "failed",
                response_data={"approved": approved, "notes": notes},
                completed_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        return type_cast("CursorResult[Any]", self._session.execute(stmt)).rowcount == 1

    # ------------------------------------------------------------------
    # What waits for the publisher's decision (publisher MCP server)
    # ------------------------------------------------------------------

    def _awaiting_publisher(self) -> Select[tuple[WorkflowStep]]:
        """This tenant's steps that wait for the publisher: an approval of either queue.

        The two queues of the admin UI: a step awaiting approval (media buy, update and
        creative steps) and a pending policy review (the policy page). A creative step
        (``sync_creatives``) is decided on the creatives review page, which sets the
        creative's status and leaves the step open, so such a step waits only while a
        creative it names, of its own requester, is still ``pending_review``.
        """
        awaiting_approval = and_(
            WorkflowStep.status.in_(AWAITING_APPROVAL_STATUSES),
            or_(
                WorkflowStep.tool_name.is_distinct_from("sync_creatives"),
                _names_a_creative_in_review(self._tenant_id),
            ),
        )
        return (
            select(WorkflowStep)
            .join(DBContext)
            .where(DBContext.tenant_id == self._tenant_id, or_(awaiting_approval, _is_pending_policy_review()))
        )

    def list_awaiting_publisher(self, *, offset: int, limit: int) -> list[WorkflowStep]:
        """One page of the steps that wait for the publisher, newest first, ties broken by step id.

        Each step's context comes in the same query (its requester is read from it).
        """
        stmt = (
            self._awaiting_publisher()
            .options(contains_eager(WorkflowStep.context))
            .order_by(*_NEWEST_FIRST.clauses())
            .offset(offset)
            .limit(limit)
        )
        return list(self._session.scalars(stmt).all())

    def count_awaiting_publisher(self) -> int:
        """How many steps wait for the publisher: the total of :meth:`list_awaiting_publisher`'s pages."""
        return self._session.scalar(select(func.count()).select_from(self._awaiting_publisher().subquery())) or 0

    def mappings_for_steps(self, step_ids: Collection[str]) -> dict[str, list[ObjectWorkflowMapping]]:
        """The object links of each of this tenant's steps *step_ids*, in link order, keyed by step id."""
        if not step_ids:
            return {}
        rows = self._session.scalars(
            select(ObjectWorkflowMapping)
            .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
            .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
            .where(ObjectWorkflowMapping.step_id.in_(list(step_ids)), DBContext.tenant_id == self._tenant_id)
            .order_by(ObjectWorkflowMapping.id)
        ).all()
        grouped: dict[str, list[ObjectWorkflowMapping]] = {}
        for mapping in rows:
            grouped.setdefault(mapping.step_id, []).append(mapping)
        return grouped

    def media_buy_ids_awaiting_approval(self, media_buy_ids: Collection[str]) -> set[str]:
        """The buys among *media_buy_ids* that a step of this tenant awaiting approval is linked to.

        The admin approves a buy through such a step (``operations.py`` reads the same link),
        so this is the set the publisher can act on now.
        """
        if not media_buy_ids:
            return set()
        return set(
            self._session.scalars(
                select(ObjectWorkflowMapping.object_id)
                .join(WorkflowStep, ObjectWorkflowMapping.step_id == WorkflowStep.step_id)
                .join(DBContext, WorkflowStep.context_id == DBContext.context_id)
                .where(
                    DBContext.tenant_id == self._tenant_id,
                    ObjectWorkflowMapping.object_type == "media_buy",
                    ObjectWorkflowMapping.object_id.in_(list(media_buy_ids)),
                    WorkflowStep.status.in_(AWAITING_APPROVAL_STATUSES),
                )
            ).all()
        )

    def principal_names(self, principal_ids: Collection[str]) -> dict[str, str]:
        """The display name of each of this tenant's principals *principal_ids*; an unknown id is absent."""
        if not principal_ids:
            return {}
        rows = self._session.execute(
            select(Principal.principal_id, Principal.name).where(
                Principal.tenant_id == self._tenant_id, Principal.principal_id.in_(list(principal_ids))
            )
        ).all()
        return {row.principal_id: row.name for row in rows}

    # ------------------------------------------------------------------
    # Context / WorkflowStep writes (no-commit; the UoW owns the boundary)
    # ------------------------------------------------------------------

    def create_context(
        self,
        *,
        principal_id: str,
        initial_conversation: list[dict[str, Any]] | None = None,
    ) -> DBContext:
        """Create a Context row inside the caller's transaction.

        Takes NO ``tenant_id``: it uses ``self._tenant_id``, so a caller
        cannot name another tenant's context. Does NOT commit.

        issue: #2002
        """
        return build_context(
            self._session,
            tenant_id=self._tenant_id,
            principal_id=principal_id,
            initial_conversation=initial_conversation,
        )

    def create_step(
        self,
        *,
        persistent_context: DBContext,
        **fields: Any,
    ) -> WorkflowStep:
        """Create a WorkflowStep row inside the caller's transaction.

        ``fields`` are forwarded verbatim to :func:`build_workflow_step`,
        which owns their names, defaults and types. This delegate deliberately
        does NOT re-enumerate them: doing so duplicated the twelve-parameter
        forwarding list that ``ContextManager.create_workflow_step`` already
        has, which the DRY ratchet (pylint R0801) correctly rejects.

        Takes the Context INSTANCE, never a bare ``context_id`` string. That
        is a correctness requirement, not a convenience: this method is the
        shared construction seam for call sites where the context id is
        BUYER-SUPPLIED (salesagent-n4vxk, salesagent-ft58z), and
        ``ContextManager.get_context`` resolves a context by id with NO tenant
        predicate. ``test_architecture_workflow_tenant_isolation.py`` matches
        only ``select()``/``session.get()`` and so cannot catch a
        construct-and-add write. Requiring the instance forces a caller
        holding a raw id to resolve it through a tenant-scoped read first.

        Raises ValueError if the context belongs to another tenant — it does
        not log-and-continue, because a cross-tenant write is not a
        degraded-service case.

        Does NOT commit.

        issue: #2002
        """
        if persistent_context.tenant_id != self._tenant_id:
            raise ValueError(
                f"Context {persistent_context.context_id} belongs to tenant {persistent_context.tenant_id}, "
                f"not {self._tenant_id} — refusing to attach a workflow step across tenants"
            )
        return build_workflow_step(self._session, context_id=persistent_context.context_id, **fields)

    # ------------------------------------------------------------------
    # ObjectWorkflowMapping writes
    # ------------------------------------------------------------------

    def add_mapping(
        self,
        *,
        step_id: str,
        object_type: str,
        object_id: str,
        action: str,
    ) -> ObjectWorkflowMapping:
        """Create and add an ObjectWorkflowMapping to the session.

        Does NOT commit — the caller (or UoW) handles that.
        """
        mapping = ObjectWorkflowMapping(
            step_id=step_id,
            object_type=object_type,
            object_id=object_id,
            action=action,
        )
        self._session.add(mapping)
        return mapping

    # ------------------------------------------------------------------
    # Principal reads (for audit logging)
    # ------------------------------------------------------------------

    def get_principal_name(self, principal_id: str) -> str | None:
        """Look up a principal's display name within the tenant.

        Returns the name string, or None if the principal is not found.
        """
        principal = self._session.scalars(
            select(Principal).filter_by(
                tenant_id=self._tenant_id,
                principal_id=principal_id,
            )
        ).first()
        return principal.name if principal else None

    # ------------------------------------------------------------------
    # WorkflowStep writes
    # ------------------------------------------------------------------

    def close_open_step_for_object(
        self,
        *,
        object_type: str,
        object_id: str,
        tool_name: str,
        status: Literal["completed", "failed"],
        result: BaseModel | None = None,
        error_message: str | None = None,
    ) -> WorkflowStep | None:
        """End the open *tool_name* step linked to an object as *status*.

        This is the buyer's task for the operation that opened the step. Once the seller
        has done its part the task is ``completed`` and *result* is its terminal payload;
        when the seller's part fails it is ``failed`` with *error_message*. A step that
        already ended (``_ENDED_STEP_STATUSES``) is left as it is. Returns the step, or
        None when the object has no open step of that tool.
        Does NOT commit — the caller handles that.
        """
        step = self._session.scalars(
            self._filtered_steps(
                statuses=None,
                tool_names=[tool_name],
                step_ids=None,
                object_type=object_type,
                object_id=object_id,
                principal_id=None,
            )
            .where(WorkflowStep.status.notin_(_ENDED_STEP_STATUSES))
            .order_by(WorkflowStep.created_at.desc())
        ).first()
        if step is None:
            return None
        return self.update_status(
            step.step_id,
            status=status,
            completed_at=datetime.now(UTC),
            # The persistence edge: the model becomes the stored document here.
            response_data=result.model_dump(mode="json") if result is not None else None,
            error_message=error_message,
        )

    def claim_for_decision(
        self,
        step_id: str,
        decision: Literal["approved", "rejected"],
        *,
        error_message: str | None = None,
    ) -> bool:
        """Move a step that awaits the seller's approval to *decision*, once.

        The one transition for both of the seller's decisions. It is one conditional
        UPDATE within the tenant, so a step is decided once: of two concurrent decisions
        the second waits on the row, then matches nothing. Returns False, and writes
        nothing, when the step is missing, belongs to another tenant, or does not await
        approval (``AWAITING_APPROVAL_STATUSES``). So a step that ended or was already
        approved is never moved back to ``approved``, and a rejection never overwrites an
        approval that is being applied or was applied.

        *error_message* is stored with the decision: the seller's reason for a rejection.
        Does NOT commit — the caller handles that.
        """
        values: dict[str, Any] = {"status": decision}
        if error_message is not None:
            values["error_message"] = error_message
        claimed = self._session.execute(
            update(WorkflowStep)
            .where(
                WorkflowStep.step_id == step_id,
                WorkflowStep.status.in_(AWAITING_APPROVAL_STATUSES),
                WorkflowStep.context_id.in_(select(DBContext.context_id).where(DBContext.tenant_id == self._tenant_id)),
            )
            .values(**values)
        )
        return type_cast("CursorResult[Any]", claimed).rowcount == 1

    def update_status(
        self,
        step_id: str,
        *,
        status: str,
        completed_at: datetime | None = None,
        response_data: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> WorkflowStep | None:
        """Update the status of a workflow step.

        Returns the updated step, or None if not found.
        Does NOT commit — the caller handles that.
        """
        step = self.get_by_step_id(step_id)
        if step is None:
            return None

        step.status = status
        if completed_at is not None:
            step.completed_at = completed_at
        if response_data is not None:
            step.response_data = response_data
        if error_message is not None:
            step.error_message = error_message
        elif status == "completed":
            # Clear error message on successful completion
            step.error_message = None

        self._session.flush()
        return step
