import hashlib
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed import seed_demo_data
from stockmesh.api.business_routes import business_router
from stockmesh.api.auth import PRIVATE, ShopBearer, find_shop_session, router as auth_router, verify_csrf
from stockmesh.api.execution_routes import execution_router
from stockmesh.api.geo_routes import geo_router
from stockmesh.api.simulation_routes import simulation_router
from stockmesh.services.execution import expire_transactions
from stockmesh.catalog.matching import match_shop_product
from stockmesh.forecasting.data import load_training_data
from stockmesh.forecasting.evaluation import train_and_evaluate
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.allocation_schemas import AllocationRequest, AllocationResult
from stockmesh.optimization.graph import build_business_graph
from stockmesh.optimization.logistics import plan_logistics
from stockmesh.optimization.logistics_schemas import LogisticsRequest, LogisticsResult
from stockmesh.optimization.procurement import plan_procurement
from stockmesh.optimization.procurement_schemas import ProcurementRequest, ProcurementResult
from stockmesh.optimization.schemas import OptimizationPolicy, OptimizationResult
from stockmesh.services.analysis import (
    MODEL_DIRECTORY,
    analyze_network_inventory,
    analyze_shop_inventory,
    analyze_shop_unmet_demand,
    refresh_alerts,
)
from stockmesh.services.csv_import import MAX_CSV_BYTES, import_sales_csv
from stockmesh.services.catalog import register_shop_product
from stockmesh.services.exports import analysis_csv
from stockmesh.services.inventory import (
    IdempotencyConflict,
    InventoryNotFound,
    InventoryOperationError,
    InsufficientStock,
    apply_inventory_operation,
    create_purchase_order,
    receive_purchase,
    set_inventory_count,
)
from stockmesh.services.scheduler import run_scheduled_alert_refresh
from stockmesh.ingestion.invoice_ocr import (
    ALLOWED_INVOICE_EXTENSIONS,
    MAX_INVOICE_BYTES,
    InvoiceScanError,
    OCRUnavailable,
    extract_invoice,
)
from stockmesh.ingestion.voice import (
    ALLOWED_AUDIO_EXTENSIONS,
    MAX_AUDIO_BYTES,
    VoiceProcessingError,
    VoiceUnavailable,
    parse_inventory_transcript,
    transcribe_audio,
)
from stockmesh.preprocessing.units import convert_quantity
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.invoice_import import confirm_invoice, save_invoice_scan
from stockmesh.services.invoice_import import save_manual_invoice
from stockmesh.services.unmet_demand import record_unmet_demand

from stockmesh.api.schemas import (
    CanonicalProductCreateRequest,
    InventoryCountRequest,
    PurchaseOrderRequest,
    PurchaseReceiptRequest,
    ShopCreateRequest,
    ShopProductCreateRequest,
    StockOperationRequest,
    UnmetDemandRequest,
    ConfirmInvoiceRequest,
    ManualInvoiceRequest,
    VoiceConfirmationRequest,
    VoiceTranscriptRequest,
)


def _database(request: Request) -> Database:
    return request.app.state.database


def _admin_access(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    expected = os.environ.get("STOCKMESH_ADMIN_TOKEN")
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Set STOCKMESH_ADMIN_TOKEN before using administration routes",
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="Invalid administrator token")


def _shop_access(
    request: Request,
    shop_id: int,
    authorization: ShopBearer,
    x_shop_id: int | None = Header(default=None, alias="X-Shop-Id"),
) -> None:
    database = _database(request)
    if authorization:
        token = authorization.credentials.strip()
        if token:
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
            with database.connection() as connection:
                key = database.execute(
                    connection,
                    "SELECT shop_id FROM shop_api_keys "
                    "WHERE key_hash = ? AND revoked_at IS NULL",
                    (digest,),
                ).fetchone()
            if key is not None and key["shop_id"] == shop_id:
                return
        raise HTTPException(status_code=401, detail="A valid shop API key is required")

    session = find_shop_session(request)
    if session is not None:
        if session['shop_id'] != shop_id:
            raise HTTPException(status_code=403, detail="This session belongs to a different shop")
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            verify_csrf(request)
        return

    allow_demo_header = (
        request.app.state.demo_mode
        and os.environ.get("STOCKMESH_ALLOW_DEMO_HEADER", "").casefold() == "true"
    )
    if allow_demo_header and x_shop_id == shop_id:
        return
    raise HTTPException(status_code=401, detail="Sign in or provide a valid shop API key")


def _ensure_shop(database: Database, shop_id: int):
    with database.connection() as connection:
        row = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
    if row is None:
        raise InventoryNotFound(f"Unknown shop: {shop_id}")


def _ensure_shop_product(database: Database, shop_id: int, shop_product_id: int):
    with database.connection() as connection:
        row = database.execute(
            connection,
            "SELECT shop_product_id FROM shop_products "
            "WHERE shop_id = ? AND shop_product_id = ?",
            (shop_id, shop_product_id),
        ).fetchone()
    if row is None:
        raise InventoryNotFound("Product does not belong to the requested shop")


def create_app(database: Database | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app_instance):
        scheduler = None
        scheduler_enabled = os.environ.get(
            "STOCKMESH_SCHEDULER_ENABLED", "true"
        ).casefold() not in {"false", "0", "no"}
        if scheduler_enabled:
            from apscheduler.schedulers.background import BackgroundScheduler

            from stockmesh.services.scheduler import run_scheduled_alert_refresh

            interval = int(os.environ.get("STOCKMESH_ALERT_INTERVAL_MINUTES", "15"))
            if interval < 1:
                raise ValueError("STOCKMESH_ALERT_INTERVAL_MINUTES must be positive")
            scheduler = BackgroundScheduler(timezone="UTC")
            scheduler.add_job(
                run_scheduled_alert_refresh,
                "interval",
                minutes=interval,
                args=[app_instance.state.database],
                id="inventory-alert-refresh",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
            scheduler.add_job(
                expire_transactions, "interval", minutes=1, args=[app_instance.state.database],
                id="execution-expiration", max_instances=1, coalesce=True, replace_existing=True,
            )
            scheduler.start()
        app_instance.state.scheduler = scheduler
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)

    app = FastAPI(
        title="StockMesh Data & Inventory API",
        version="0.1.0",
        description=(
            "Shop-scoped inventory, sales ingestion, demand analysis, and model operations. "
            "Forecasts are decision support and require merchant review."
        ),
        lifespan=lifespan,
    )
    app.state.database = database or Database()
    configured_demo_mode = os.environ.get("STOCKMESH_DEMO_MODE", "true").casefold()
    app.state.demo_mode = (
        app.state.database.demo_mode and configured_demo_mode in {"true", "1", "yes"}
    )
    migrate(app.state.database)
    app.include_router(auth_router)
    app.include_router(execution_router(_database, _admin_access, _shop_access))
    app.include_router(geo_router(_database, _admin_access, _shop_access))
    app.include_router(business_router(_database, _admin_access, _shop_access))
    app.include_router(simulation_router(_admin_access))
    app.mount("/geo-assets", StaticFiles(directory=Path(__file__).resolve().parents[1] / "static"), name="geo-assets")

    @app.exception_handler(InventoryNotFound)
    async def inventory_not_found_handler(_request, error):
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(InsufficientStock)
    async def insufficient_stock_handler(_request, error):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(IdempotencyConflict)
    async def idempotency_conflict_handler(_request, error):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(InventoryOperationError)
    async def inventory_operation_handler(_request, error):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(ValueError)
    async def invalid_operation_handler(_request, error):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(OCRUnavailable)
    async def ocr_unavailable_handler(_request, error):
        return JSONResponse(status_code=503, content={"detail": str(error)})

    @app.exception_handler(InvoiceScanError)
    async def invoice_scan_error_handler(_request, error):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(VoiceUnavailable)
    async def voice_unavailable_handler(_request, error):
        return JSONResponse(status_code=503, content={"detail": str(error)})

    @app.exception_handler(VoiceProcessingError)
    async def voice_processing_error_handler(_request, error):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.get("/health")
    def health(db: Database = Depends(_database)):
        with db.connection() as connection:
            db.execute(connection, "SELECT 1").fetchone()
        return {
            "status": "ok",
            "database": "sqlite" if db.is_sqlite else "postgresql",
        }

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request):
        if find_shop_session(request) is None:
            return RedirectResponse('/login', headers=PRIVATE)
        html_path = Path(__file__).resolve().parents[1] / "static" / "dashboard.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"), headers=PRIVATE)

    @app.get("/shops/{shop_id}")
    def get_shop(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        with db.connection() as connection:
            shop = db.execute(
                connection,
                "SELECT shop_id, name, city, timezone, size_tier "
                "FROM shops WHERE shop_id = ?",
                (shop_id,),
            ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        return dict(shop)

    @app.get("/shops/{shop_id}/products")
    def list_products(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        with db.connection() as connection:
            products = db.execute(
                connection,
                "SELECT sp.shop_product_id, sp.source_sku, sp.raw_name, "
                "sp.canonical_product_id, cp.standard_name, cp.category, sp.unit, "
                "sp.lead_time_days, sp.selling_price, i.current_stock, "
                "i.reserved_stock, i.outstanding_backorders "
                "FROM shop_products sp "
                "JOIN canonical_products cp USING (canonical_product_id) "
                "JOIN inventory i USING (shop_product_id) "
                "WHERE sp.shop_id = ? ORDER BY sp.shop_product_id",
                (shop_id,),
            ).fetchall()
        return {"shop_id": shop_id, "products": [dict(row) for row in products]}

    @app.get("/shops/{shop_id}/sales")
    def list_sales(
        shop_id: int,
        shop_product_id: int | None = Query(default=None, gt=0),
        from_date: date | None = Query(default=None, alias="from"),
        to_date: date | None = Query(default=None, alias="to"),
        limit: int = Query(default=500, ge=1, le=5000),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        if from_date and to_date and from_date > to_date:
            raise ValueError("'from' date must not be later than 'to' date")
        if shop_product_id is not None:
            _ensure_shop_product(db, shop_id, shop_product_id)
        conditions = ["sp.shop_id = ?"]
        parameters = [shop_id]
        if shop_product_id is not None:
            conditions.append("hs.shop_product_id = ?")
            parameters.append(shop_product_id)
        if from_date is not None:
            conditions.append("hs.sale_date >= ?")
            parameters.append(from_date.isoformat())
        if to_date is not None:
            conditions.append("hs.sale_date <= ?")
            parameters.append(to_date.isoformat())
        parameters.append(limit)
        with db.connection() as connection:
            rows = db.execute(
                connection,
                "SELECT hs.shop_product_id, hs.sale_date, hs.quantity_sold, "
                "hs.sales_amount, hs.is_local_event, hs.is_synthetic "
                "FROM historical_sales hs "
                "JOIN shop_products sp USING (shop_product_id) "
                f"WHERE {' AND '.join(conditions)} "
                "ORDER BY hs.sale_date DESC, hs.shop_product_id LIMIT ?",
                parameters,
            ).fetchall()
        return {"shop_id": shop_id, "sales": [dict(row) for row in rows]}

    @app.get("/shops/{shop_id}/inventory/{shop_product_id}")
    def get_inventory(
        shop_id: int,
        shop_product_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop_product(db, shop_id, shop_product_id)
        with db.connection() as connection:
            row = db.execute(
                connection,
                "SELECT i.shop_product_id, i.current_stock, i.reserved_stock, "
                "i.outstanding_backorders, i.updated_at, sp.unit "
                "FROM inventory i JOIN shop_products sp USING (shop_product_id) "
                "WHERE i.shop_product_id = ?",
                (shop_product_id,),
            ).fetchone()
        if row is None:
            raise InventoryNotFound(f"Inventory not found for product {shop_product_id}")
        result = dict(row)
        result["available_stock"] = (
            result["current_stock"] - result["reserved_stock"]
        )
        return result

    @app.post("/shops/{shop_id}/inventory/{shop_product_id}/operations")
    def inventory_operation(
        shop_id: int,
        shop_product_id: int,
        body: StockOperationRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop_product(db, shop_id, shop_product_id)
        return apply_inventory_operation(
            db,
            shop_product_id,
            body.operation,
            body.quantity,
            idempotency_key=body.idempotency_key,
            note=body.note,
        )

    @app.post("/shops/{shop_id}/inventory/{shop_product_id}/count")
    def set_stock_count(
        shop_id: int,
        shop_product_id: int,
        body: InventoryCountRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop_product(db, shop_id, shop_product_id)
        return set_inventory_count(
            db,
            shop_product_id,
            body.current_stock,
            idempotency_key=body.idempotency_key,
            note=body.note,
        )

    @app.post("/shops/{shop_id}/purchase-orders")
    def add_purchase_order(
        shop_id: int,
        body: PurchaseOrderRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        return create_purchase_order(
            db,
            shop_id,
            body.shop_product_id,
            body.quantity,
            body.expected_at.isoformat(),
            body.order_number,
        )

    @app.post("/shops/{shop_id}/purchase-orders/{purchase_id}/receive")
    def receive_order(
        shop_id: int,
        purchase_id: int,
        body: PurchaseReceiptRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        with db.connection() as connection:
            order = db.execute(
                connection,
                "SELECT shop_id FROM incoming_purchases WHERE purchase_id = ?",
                (purchase_id,),
            ).fetchone()
        if order is None or order["shop_id"] != shop_id:
            raise InventoryNotFound("Purchase order does not belong to the requested shop")
        return receive_purchase(
            db,
            purchase_id,
            body.quantity,
            idempotency_key=body.idempotency_key,
        )

    @app.post("/shops/{shop_id}/unmet-demand")
    def add_unmet_demand(
        shop_id: int,
        body: UnmetDemandRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        return record_unmet_demand(
            db,
            shop_id=shop_id,
            shop_product_id=body.shop_product_id,
            unresolved_product_name=body.unresolved_product_name,
            requested_quantity=body.requested_quantity,
            fulfilled_quantity=body.fulfilled_quantity,
            occurred_at=body.occurred_at.isoformat(),
            reason=body.reason,
            confirmed_shared_id=body.confirmed_shared_id,
        )

    @app.post("/shops/{shop_id}/sales/import")
    async def upload_sales(
        shop_id: int,
        file: UploadFile = File(...),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        if Path(file.filename or "").suffix.casefold() != ".csv":
            raise HTTPException(status_code=415, detail="Upload a .csv file")
        content = await file.read(MAX_CSV_BYTES + 1)
        if len(content) > MAX_CSV_BYTES:
            raise HTTPException(status_code=413, detail="CSV file exceeds the 10 MB limit")
        return import_sales_csv(db, shop_id, content)

    @app.post("/shops/{shop_id}/invoices/scan")
    async def scan_invoice(
        shop_id: int,
        file: UploadFile = File(...),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        if Path(file.filename or "").suffix.casefold() not in ALLOWED_INVOICE_EXTENSIONS:
            raise HTTPException(
                status_code=415, detail="Upload a PNG, JPEG, TIFF, or PDF invoice"
            )
        content = await file.read(MAX_INVOICE_BYTES + 1)
        if len(content) > MAX_INVOICE_BYTES:
            raise HTTPException(
                status_code=413, detail="Invoice file exceeds the 20 MB limit"
            )
        _ensure_shop(db, shop_id)
        extracted = await run_in_threadpool(
            extract_invoice, content, file.filename or ""
        )
        for line in extracted["lines"]:
            line["product_suggestion"] = match_shop_product(
                db, shop_id, line["description"]
            )
        return save_invoice_scan(
            db, shop_id, hashlib.sha256(content).hexdigest(), extracted
        )

    @app.post("/shops/{shop_id}/invoices/manual")
    def enter_invoice_manually(
        shop_id: int,
        body: ManualInvoiceRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        extracted = {
            "invoice_number": body.invoice_number,
            "invoice_date_text": (
                body.invoice_date.isoformat() if body.invoice_date else None
            ),
            "supplier_name": body.supplier_name,
            "lines": [
                line.model_dump(mode="json")
                for line in body.lines
            ],
            "source": "manual_entry",
            "requires_manual_review": True,
        }
        result = save_manual_invoice(
            db, shop_id, body.invoice_number, extracted
        )
        result["product_suggestions"] = [
            match_shop_product(db, shop_id, line.description)
            for line in body.lines
        ]
        return result

    @app.post("/shops/{shop_id}/invoices/{invoice_import_id}/confirm")
    def confirm_scanned_invoice(
        shop_id: int,
        invoice_import_id: int,
        body: ConfirmInvoiceRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        return confirm_invoice(db, shop_id, invoice_import_id, body.lines)

    @app.post("/shops/{shop_id}/voice/parse")
    def parse_voice_text(
        shop_id: int,
        body: VoiceTranscriptRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        command = parse_inventory_transcript(body.transcript)
        suggestion = (
            match_shop_product(db, shop_id, command["product_name"])
            if command["product_name"]
            else None
        )
        return {"command": command, "product_suggestion": suggestion}

    @app.post("/shops/{shop_id}/voice/transcribe")
    async def transcribe_voice(
        shop_id: int,
        file: UploadFile = File(...),
        language: Literal["en", "hi"] | None = None,
        task: Literal["transcribe", "translate"] = "transcribe",
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        if Path(file.filename or "").suffix.casefold() not in ALLOWED_AUDIO_EXTENSIONS:
            raise HTTPException(
                status_code=415,
                detail="Upload a WAV, MP3, M4A, FLAC, OGG, or MP4 audio file",
            )
        content = await file.read(MAX_AUDIO_BYTES + 1)
        if len(content) > MAX_AUDIO_BYTES:
            raise HTTPException(
                status_code=413, detail="Audio file exceeds the 25 MB limit"
            )
        result = await run_in_threadpool(
            transcribe_audio,
            content,
            file.filename or "",
            language=language,
            task=task,
            model_size=os.environ.get("STOCKMESH_WHISPER_MODEL", "base"),
        )
        product_name = result["command"]["product_name"]
        result["product_suggestion"] = (
            match_shop_product(db, shop_id, product_name) if product_name else None
        )
        return result

    @app.post("/shops/{shop_id}/voice/confirm")
    def confirm_voice_command(
        shop_id: int,
        body: VoiceConfirmationRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        if not body.confirmed:
            raise HTTPException(
                status_code=409,
                detail="Voice commands must be explicitly confirmed before applying stock changes",
            )
        with db.connection() as connection:
            product = db.execute(
                connection,
                "SELECT shop_product_id, unit FROM shop_products "
                "WHERE shop_id = ? AND shop_product_id = ?",
                (shop_id, body.shop_product_id),
            ).fetchone()
        if product is None:
            raise InventoryNotFound("Product does not belong to the requested shop")
        quantity = convert_quantity(body.quantity, body.unit, product["unit"])
        if body.operation == "set_current_stock":
            result = set_inventory_count(
                db,
                body.shop_product_id,
                quantity,
                idempotency_key=body.idempotency_key,
                note="Merchant-confirmed voice input",
            )
        else:
            result = apply_inventory_operation(
                db,
                body.shop_product_id,
                body.operation,
                quantity,
                idempotency_key=body.idempotency_key,
                note="Merchant-confirmed voice input",
            )
        return {"confirmed": True, "inventory": result}

    @app.get("/shops/{shop_id}/analysis")
    def shop_analysis(
        shop_id: int,
        horizon_days: int = Query(default=7, ge=1, le=30),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        return analyze_shop_inventory(
            db, shop_id, requested_horizon_days=horizon_days
        )

    @app.get("/shops/{shop_id}/forecasts")
    def shop_forecasts(
        shop_id: int,
        horizon_days: int = Query(default=7, ge=1, le=30),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        report = analyze_shop_inventory(
            db, shop_id, requested_horizon_days=horizon_days
        )
        return {
            "shop_id": shop_id,
            "as_of_date": report["as_of_date"],
            "requested_horizon_days": report["requested_horizon_days"],
            "forecasts": [
                {
                    "shop_product_id": item["shop_product_id"],
                    "canonical_product_id": item["canonical_product_id"],
                    "product_name": item["product_name"],
                    "unit": item["unit"],
                    "predicted_demand": item["predicted_demand"],
                    "forecast_method": item["forecast_method"],
                    "forecast_confidence": item["forecast_confidence"],
                    "daily_forecast": item["daily_forecast"],
                    "data_quality_flag": item["data_quality_flag"],
                }
                for item in report["products"]
            ],
        }

    @app.get("/shops/{shop_id}/model-evaluation")
    def shop_model_evaluation(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        metadata_path = MODEL_DIRECTORY / "metadata.json"
        if not metadata_path.is_file():
            return {"available": False, "detail": "No evaluated model is currently saved"}
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        return {
            "available": True,
            "selected_method": metadata["selected_method"],
            "selection_horizon_days": metadata.get("selection_horizon_days"),
            "training_date": metadata["training_date"],
            "validation_cutoff_date": metadata.get("validation_cutoff_date"),
            "test_cutoff_date": metadata.get("test_cutoff_date"),
            "training_data_is_synthetic": metadata.get(
                "training_data_is_synthetic", False
            ),
            "contains_synthetic_data": metadata.get("contains_synthetic_data", False),
            "training_data": metadata.get("training_data"),
            "accuracy_warning": metadata["synthetic_data_warning"],
            "validation_metrics": metadata.get("validation_metrics"),
            "metrics": metadata["evaluation"],
        }

    @app.get("/shops/{shop_id}/stock-recommendations")
    def shop_stock_recommendations(
        shop_id: int,
        horizon_days: int = Query(default=7, ge=1, le=30),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        report = analyze_shop_inventory(
            db, shop_id, requested_horizon_days=horizon_days
        )
        fields = (
            "shop_id", "shop_product_id", "canonical_product_id", "product_name",
            "product_category", "unit", "current_stock", "reserved_stock",
            "available_stock", "confirmed_incoming_stock",
            "overdue_purchase_stock", "outstanding_backorders", "predicted_demand",
            "safety_stock", "target_inventory", "inventory_position", "surplus",
            "transferable_surplus", "shortage", "unmet_demand", "procurement_cost",
            "selling_price", "replenishment_lead_time", "latitude", "longitude",
            "forecast_horizon_days", "protection_period_days", "forecast_method",
            "forecast_confidence", "forecast_freshness", "data_age_days",
            "freshness_threshold_days", "data_quality_flag", "data_provenance",
            "transfer_allowed", "transfer_recommendation_status", "actionable",
            "non_actionable_reasons", "as_of_date",
        )
        return {
            "shop_id": shop_id,
            "as_of_date": report["as_of_date"],
            "products": [
                {field: item[field] for field in fields}
                for item in report["products"]
            ],
        }

    @app.get("/shops/{shop_id}/exports/analysis")
    def export_shop_analysis(
        shop_id: int,
        format: Literal["json", "csv"] = "json",
        horizon_days: int = Query(default=7, ge=1, le=30),
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        report = analyze_shop_inventory(
            db, shop_id, requested_horizon_days=horizon_days
        )
        if format == "csv":
            return Response(
                content=analysis_csv(report),
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="stockmesh-shop-{shop_id}-analysis.csv"'
                    )
                },
            )
        return report

    @app.get("/shops/{shop_id}/unmet-demand/analysis")
    def unmet_demand_analysis(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        return analyze_shop_unmet_demand(db, shop_id)

    @app.get("/shops/{shop_id}/alerts")
    def list_alerts(
        shop_id: int,
        active_only: bool = True,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        query = (
            "SELECT a.alert_id, a.shop_product_id, a.alert_type, a.as_of_date, "
            "a.message, a.active, a.created_at "
            "FROM inventory_alerts a "
            "JOIN shop_products sp USING (shop_product_id) WHERE sp.shop_id = ?"
        )
        if active_only:
            query += " AND a.active = TRUE"
        query += " ORDER BY a.created_at DESC"
        with db.connection() as connection:
            rows = db.execute(connection, query, (shop_id,)).fetchall()
        return {"shop_id": shop_id, "alerts": [dict(row) for row in rows]}

    @app.post("/shops/{shop_id}/alerts/refresh")
    def update_alerts(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
        horizon_days: int = Query(default=7, ge=1, le=30),
    ):
        _ensure_shop(db, shop_id)
        return {"shop_id": shop_id, "created_alerts": refresh_alerts(db, shop_id, requested_horizon_days=horizon_days)}

    @app.get("/admin/network/analysis", dependencies=[Depends(_admin_access)])
    def network_analysis(
        horizon_days: int = Query(default=7, ge=1, le=30),
        db: Database = Depends(_database),
    ):
        return analyze_network_inventory(db, requested_horizon_days=horizon_days)

    @app.post("/admin/optimization/candidates", dependencies=[Depends(_admin_access)])
    def optimization_candidates(
        policy: OptimizationPolicy, db: Database = Depends(_database)
    ) -> OptimizationResult:
        network = analyze_network_inventory(db, requested_horizon_days=policy.horizon_days)
        _, result = build_business_graph(network, policy)
        return result

    @app.post("/admin/optimization/allocations", dependencies=[Depends(_admin_access)])
    def optimization_allocations(
        request: AllocationRequest, db: Database = Depends(_database)
    ) -> AllocationResult:
        network = analyze_network_inventory(db, requested_horizon_days=request.policy.horizon_days)
        return allocate_inventory(network, request)

    @app.post("/admin/optimization/procurement", dependencies=[Depends(_admin_access)])
    def procurement_recommendations(
        request: ProcurementRequest, db: Database = Depends(_database)
    ) -> ProcurementResult:
        network = analyze_network_inventory(db, requested_horizon_days=request.allocation.policy.horizon_days)
        allocation = allocate_inventory(network, request.allocation)
        return plan_procurement(network, allocation, request)

    @app.post("/admin/optimization/logistics", dependencies=[Depends(_admin_access)])
    def logistics_recommendations(
        request: LogisticsRequest, db: Database = Depends(_database)
    ) -> LogisticsResult:
        network = analyze_network_inventory(
            db, requested_horizon_days=request.procurement.allocation.policy.horizon_days
        )
        return plan_logistics(network, request)

    @app.post("/admin/demo/seed", dependencies=[Depends(_admin_access)])
    def seed_demo(db: Database = Depends(_database)):
        if not app.state.demo_mode:
            raise HTTPException(
                status_code=403, detail="Demo seeding is disabled for this database"
            )
        return seed_demo_data(db)

    @app.post("/admin/shops", dependencies=[Depends(_admin_access)])
    def create_shop(
        body: ShopCreateRequest,
        db: Database = Depends(_database),
    ):
        with db.transaction() as connection:
            cursor = db.execute(
                connection,
                "INSERT INTO shops "
                "(name, city, timezone, latitude, longitude, size_tier) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING shop_id",
                (
                    body.name.strip(),
                    body.city.strip(),
                    body.timezone,
                    body.latitude,
                    body.longitude,
                    body.size_tier,
                ),
            )
            shop_id = cursor.fetchone()["shop_id"]
        return {"shop_id": shop_id, "name": body.name, "city": body.city}

    @app.post("/admin/catalog/products", dependencies=[Depends(_admin_access)])
    def create_canonical_product(
        body: CanonicalProductCreateRequest,
        db: Database = Depends(_database),
    ):
        package_unit = normalize_unit(body.package_unit)
        base_unit = normalize_unit(body.base_unit)
        with db.transaction() as connection:
            cursor = db.execute(
                connection,
                "INSERT INTO canonical_products "
                "(standard_name, brand, variant, package_size, package_unit, "
                "category, base_unit) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "RETURNING canonical_product_id",
                (
                    body.standard_name.strip(),
                    body.brand.strip(),
                    body.variant.strip(),
                    body.package_size,
                    package_unit,
                    body.category.strip(),
                    base_unit,
                ),
            )
            canonical_product_id = cursor.fetchone()["canonical_product_id"]
        return {
            "canonical_product_id": canonical_product_id,
            "standard_name": body.standard_name.strip(),
            "package_unit": package_unit,
            "base_unit": base_unit,
        }

    @app.get("/shops/{shop_id}/catalog/products")
    def list_canonical_products(
        shop_id: int,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        with db.connection() as connection:
            rows = db.execute(
                connection,
                "SELECT canonical_product_id, standard_name, brand, variant, "
                "package_size, package_unit, category, base_unit "
                "FROM canonical_products ORDER BY standard_name",
            ).fetchall()
        return {"products": [dict(row) for row in rows]}

    @app.post("/shops/{shop_id}/products")
    def create_shop_product(
        shop_id: int,
        body: ShopProductCreateRequest,
        _scope: None = Depends(_shop_access),
        db: Database = Depends(_database),
    ):
        return register_shop_product(
            db,
            shop_id,
            canonical_product_id=body.canonical_product_id,
            source_sku=body.source_sku,
            raw_name=body.raw_name,
            unit=body.unit,
            barcode=body.barcode,
            lead_time_days=body.lead_time_days,
            reorder_point=body.reorder_point,
            selling_price=body.selling_price,
            procurement_cost=body.procurement_cost,
            initial_stock=body.initial_stock,
        )

    @app.post("/admin/shops/{shop_id}/api-keys", dependencies=[Depends(_admin_access)])
    def create_shop_api_key(
        shop_id: int,
        key_name: str = Query(default="integration", min_length=1, max_length=100),
        db: Database = Depends(_database),
    ):
        _ensure_shop(db, shop_id)
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with db.transaction() as connection:
            cursor = db.execute(
                connection,
                "INSERT INTO shop_api_keys (shop_id, key_hash, key_name) "
                "VALUES (?, ?, ?) RETURNING api_key_id",
                (shop_id, digest, key_name),
            )
            api_key_id = cursor.fetchone()["api_key_id"]
        return {
            "shop_id": shop_id,
            "api_key_id": api_key_id,
            "key_name": key_name,
            "api_key": token,
        }

    @app.post(
        "/admin/shops/{shop_id}/api-keys/{api_key_id}/revoke",
        dependencies=[Depends(_admin_access)],
    )
    def revoke_shop_api_key(
        shop_id: int,
        api_key_id: int,
        db: Database = Depends(_database),
    ):
        with db.transaction() as connection:
            updated = db.execute(
                connection,
                "UPDATE shop_api_keys SET revoked_at = CURRENT_TIMESTAMP "
                "WHERE api_key_id = ? AND shop_id = ? AND revoked_at IS NULL",
                (api_key_id, shop_id),
            )
        if updated.rowcount != 1:
            raise InventoryNotFound("Active API key not found for this shop")
        return {"shop_id": shop_id, "api_key_id": api_key_id, "revoked": True}

    @app.post("/admin/models/train", dependencies=[Depends(_admin_access)])
    def train_model(db: Database = Depends(_database)):
        data = load_training_data(db)
        if data["sales"].empty:
            raise ValueError("No historical sales are available for model evaluation")
        report = train_and_evaluate(
            data["sales"],
            data["unmet_demand"],
            shops=data["shops"],
            products=data["products"],
        )
        return {
            "selected_method": report["selected_method"],
            "selection_horizon_days": report["selection_horizon_days"],
            "cutoff_date": report["cutoff_date"],
            "validation_cutoff_date": report["validation_cutoff_date"],
            "training_rows": report["training_rows"],
            "validation_metrics": report["validation_metrics"],
            "metrics": report["metrics"],
            "training_data_is_synthetic": report["training_data_is_synthetic"],
            "training_data": report["training_data"],
            "accuracy_warning": report["accuracy_warning"],
            "generated_at": report["generated_at"],
        }

    @app.get("/admin/models/evaluation", dependencies=[Depends(_admin_access)])
    def model_evaluation():
        metadata_path = MODEL_DIRECTORY / "metadata.json"
        if not metadata_path.is_file():
            raise HTTPException(
                status_code=404, detail="No evaluated model is currently saved"
            )
        return json.loads(metadata_path.read_text(encoding="utf-8"))

    @app.post("/admin/alerts/refresh", dependencies=[Depends(_admin_access)])
    def refresh_all_alerts(db: Database = Depends(_database)):
        return run_scheduled_alert_refresh(db)

    return app


app = create_app()
