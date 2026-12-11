from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from stockmesh.analytics.business_exports import report_csv
from stockmesh.analytics.business_report import business_report
from stockmesh.analytics.business_schemas import BusinessReport, ReportFilters, SectionName
from stockmesh.api.auth import ShopBearer
from stockmesh.api.geo_routes import PrivateMapRoute
from stockmesh.db.database import Database


ExportName = Literal["overview", "finance", "inventory", "slow-moving", "demand", "procurement", "logistics",
                     "transactions", "sustainability", "settlements", "trends", "recommendations"]


def business_router(database, admin_access, shop_access):
    router = APIRouter(tags=["business intelligence"], route_class=PrivateMapRoute)
    db_dependency = Annotated[Database, Depends(database)]
    query_filters = Annotated[ReportFilters, Query()]
    protected = [Depends(admin_access)]
    admin = "/admin/analytics"
    shops = "/shops/{shop_id}/analytics"

    def authenticated_shop(request: Request, shop_id: int, authorization: ShopBearer):
        shop_access(request, shop_id, authorization, None)
        return shop_id

    own_shop = Annotated[int, Depends(authenticated_shop)]

    def read(db, filters, shop=None, section=None, slow_only=False):
        if shop is not None and filters.shop_id not in (None, shop):
            raise HTTPException(403, "This analytics view requires the matching shop credentials")
        return business_report(db, filters, shop_scope=shop, section=section, slow_only=slow_only)

    def download(db, filters, report_name, shop=None):
        section = {"slow-moving": "inventory", "settlements": "finance", "trends": None}.get(report_name, report_name)
        report = read(db, filters, shop=shop, section=section, slow_only=report_name == "slow-moving")
        return Response(
            report_csv(report, trends_only=report_name == "trends"), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="stockmesh-{report_name}.csv"'},
        )

    @router.get("/dashboard/analytics", include_in_schema=False)
    def dashboard():
        return FileResponse(Path(__file__).resolve().parents[1] / "static" / "business-dashboard.html")

    @router.get(admin, response_model=BusinessReport, dependencies=protected)
    def network(filters: query_filters, db: db_dependency):
        return read(db, filters)

    @router.get(shops, response_model=BusinessReport)
    def own(filters: query_filters, db: db_dependency, shop: own_shop):
        return read(db, filters, shop=shop)

    @router.get(admin + "/reports/{report_name}.csv", dependencies=protected)
    def network_export(report_name: ExportName, filters: query_filters, db: db_dependency):
        return download(db, filters, report_name)

    @router.get(shops + "/reports/{report_name}.csv")
    def own_export(report_name: ExportName, filters: query_filters, db: db_dependency, shop: own_shop):
        return download(db, filters, report_name, shop)

    @router.get(admin + "/{section}", response_model=BusinessReport, dependencies=protected)
    def network_section(section: SectionName, filters: query_filters, db: db_dependency):
        return read(db, filters, section=section)

    @router.get(shops + "/{section}", response_model=BusinessReport)
    def own_section(section: SectionName, filters: query_filters, db: db_dependency, shop: own_shop):
        return read(db, filters, shop=shop, section=section)

    return router
