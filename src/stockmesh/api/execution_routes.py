from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from stockmesh.api.auth import ShopBearer
from stockmesh.api.execution_schemas import (
    ApprovalRequest, AuditEvent, CommandResult, DeliveryRequest, DispatchGrantResponse, DisputeRequest, LineRequest,
    ProposalRequest, ResolutionRequest, ReturnRequest, RevisionRequest, SettlementRequest,
    TokenRequest, TokenResponse, TransactionView,
)
from stockmesh.db.database import Database
from stockmesh.services.execution import dispatch_actor, execute, expire_transactions, issue_dispatch_grant, now_epoch
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN
from stockmesh.services.execution_views import admin_snapshot, audit_history, list_transactions, transaction_view


Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def execution_router(database, admin_access, shop_access):
    router = APIRouter(tags=["transaction execution"])
    admin = "/admin/execution/transactions"
    shops = "/shops/{shop_id}/execution/transactions"

    def authenticated_shop(
        request: Request, shop_id: int, authorization: ShopBearer,
    ) -> str:
        # Lifecycle writes require the real shop credential, even in SQLite demo mode.
        shop_access(request, shop_id, authorization, None)
        return f"shop:{shop_id}"

    Db = Annotated[Database, Depends(database)]
    Shop = Annotated[str, Depends(authenticated_shop)]
    admin_dependencies = [Depends(admin_access)]

    def run(db, tx, actor, action, body, key):
        result = execute(db, tx, actor, action, body, key)
        if result.get("error"):
            raise HTTPException(status_code=409, detail=result["error"])
        return result

    @router.post(admin, dependencies=admin_dependencies, status_code=201)
    def propose(body: ProposalRequest, key: Key, db: Db) -> CommandResult:
        return create_proposal(db, body, key, now_epoch())

    @router.post(admin + "/{transaction_id}/replan", dependencies=admin_dependencies, status_code=201)
    def replan(transaction_id: str, body: ProposalRequest, key: Key, db: Db) -> CommandResult:
        return create_proposal(db, body, key, now_epoch(), replacement_of=transaction_id)

    @router.post(admin + "/expire", dependencies=admin_dependencies)
    def expire(db: Db):
        return {"expired_or_released": expire_transactions(db)}

    @router.get(admin, dependencies=admin_dependencies)
    def admin_list(db: Db, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> list[TransactionView]:
        return list_transactions(db, ADMIN, limit)

    @router.get(shops)
    def shop_list(db: Db, actor: Shop, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> list[TransactionView]:
        return list_transactions(db, actor, limit)

    @router.get(admin + "/{transaction_id}", dependencies=admin_dependencies)
    def admin_detail(transaction_id: str, db: Db) -> TransactionView:
        with db.connection() as connection:
            return transaction_view(db, connection, transaction_id, ADMIN)

    @router.get(shops + "/{transaction_id}")
    def shop_detail(transaction_id: str, db: Db, actor: Shop) -> TransactionView:
        with db.connection() as connection:
            return transaction_view(db, connection, transaction_id, actor)

    @router.get(admin + "/{transaction_id}/audit", dependencies=admin_dependencies)
    def admin_audit(transaction_id: str, db: Db) -> list[AuditEvent]:
        return audit_history(db, transaction_id, ADMIN)

    @router.get(shops + "/{transaction_id}/audit")
    def shop_audit(transaction_id: str, db: Db, actor: Shop) -> list[AuditEvent]:
        return audit_history(db, transaction_id, actor)

    @router.get(admin + "/{transaction_id}/plan", dependencies=admin_dependencies)
    def inspect_plan(transaction_id: str, db: Db):
        return admin_snapshot(db, transaction_id)

    @router.post(admin + "/{transaction_id}/terms", dependencies=admin_dependencies)
    def revise(transaction_id: str, body: RevisionRequest, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "revise", body, key)

    @router.post(shops + "/{transaction_id}/approval")
    def approve(transaction_id: str, body: ApprovalRequest, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "approve", body, key)

    @router.post(admin + "/{transaction_id}/reserve", dependencies=admin_dependencies)
    def reserve(transaction_id: str, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "reserve", None, key)

    @router.post(admin + "/{transaction_id}/confirm-suppliers", dependencies=admin_dependencies)
    def confirm_suppliers(transaction_id: str, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "confirm-suppliers", None, key)

    @router.post(admin + "/{transaction_id}/schedule", dependencies=admin_dependencies)
    def schedule(transaction_id: str, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "schedule", None, key)

    @router.post(admin + "/{transaction_id}/dispatch", dependencies=admin_dependencies)
    def dispatch(transaction_id: str, body: LineRequest, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "dispatch", body, key)

    @router.post(admin + "/{transaction_id}/dispatch-grant", dependencies=admin_dependencies)
    def dispatch_grant(transaction_id: str, body: LineRequest, db: Db) -> DispatchGrantResponse:
        return issue_dispatch_grant(db, transaction_id, body)

    @router.post("/execution/shipments/{transaction_id}/dispatch")
    def carrier_dispatch(
        transaction_id: str, body: LineRequest, key: Key, db: Db,
        token: Annotated[str, Header(alias="X-Dispatch-Token", min_length=1, max_length=160)],
    ) -> CommandResult:
        actor = dispatch_actor(db, transaction_id, body.line_id, token)
        if actor is None:
            raise HTTPException(status_code=401, detail="Invalid dispatch token")
        return run(db, transaction_id, actor, "dispatch", body, key)

    @router.post(admin + "/{transaction_id}/verification-token", dependencies=admin_dependencies)
    def verification_token(transaction_id: str, body: TokenRequest, db: Db) -> TokenResponse:
        return issue_token(db, transaction_id, body)

    @router.post(shops + "/{transaction_id}/deliveries")
    def deliver(transaction_id: str, body: DeliveryRequest, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "deliver", body, key)

    @router.post(shops + "/{transaction_id}/returns")
    def stock_return(transaction_id: str, body: ReturnRequest, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "return", body, key)

    @router.post(admin + "/{transaction_id}/returns", dependencies=admin_dependencies)
    def simulated_supplier_return(transaction_id: str, body: ReturnRequest, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "return", body, key)

    @router.post(shops + "/{transaction_id}/disputes")
    def dispute(transaction_id: str, body: DisputeRequest, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "dispute", body, key)

    @router.post(admin + "/{transaction_id}/disputes/resolve", dependencies=admin_dependencies)
    def resolve(transaction_id: str, body: ResolutionRequest, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "resolve", body, key)

    @router.post(shops + "/{transaction_id}/settlements")
    def shop_settlement(transaction_id: str, body: SettlementRequest, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "settle", body, key)

    @router.post(admin + "/{transaction_id}/settlements", dependencies=admin_dependencies)
    def admin_settlement(transaction_id: str, body: SettlementRequest, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "settle", body, key)

    @router.post(admin + "/{transaction_id}/cancel", dependencies=admin_dependencies)
    def admin_cancel(transaction_id: str, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "cancel", None, key)

    @router.post(shops + "/{transaction_id}/cancel")
    def shop_cancel(transaction_id: str, key: Key, db: Db, actor: Shop) -> CommandResult:
        return run(db, transaction_id, actor, "cancel", None, key)

    @router.post(admin + "/{transaction_id}/complete", dependencies=admin_dependencies)
    def complete(transaction_id: str, key: Key, db: Db) -> CommandResult:
        return run(db, transaction_id, ADMIN, "complete", None, key)

    return router
