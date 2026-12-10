import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from stockmesh.api.geo_routes import PrivateMapRoute
from stockmesh.db.database import PROJECT_ROOT
from stockmesh.simulation.jobs import ExperimentJobs, JobBusy, JobStatus, Workload


def simulation_router(admin_access):
    router = APIRouter(tags=["digital twin"], route_class=PrivateMapRoute)
    jobs = ExperimentJobs(Path(os.getenv("STOCKMESH_EXPERIMENT_DIR", str(PROJECT_ROOT / "data" / "experiments"))))
    admin = [Depends(admin_access)]
    prefix = "/admin/simulations"

    def read(job_id):
        try:
            return jobs.status(job_id)
        except FileNotFoundError as error:
            raise HTTPException(404, "Experiment not found") from error

    @router.get("/dashboard/simulation", include_in_schema=False)
    def dashboard():
        return FileResponse(Path(__file__).resolve().parents[1] / "static" / "simulation.html")

    @router.post(prefix, response_model=JobStatus, dependencies=admin, status_code=202)
    def start(body: Workload):
        try:
            return jobs.start(body)
        except JobBusy as error:
            raise HTTPException(409, str(error)) from error

    @router.get(prefix + "/{job_id}", response_model=JobStatus, dependencies=admin)
    def status(job_id: UUID):
        return read(job_id)

    @router.post(prefix + "/{job_id}/cancel", response_model=JobStatus, dependencies=admin)
    def cancel(job_id: UUID):
        read(job_id)
        return jobs.cancel(job_id)

    @router.get(prefix + "/{job_id}/report.{kind}", dependencies=admin)
    def download(job_id: UUID, kind: Literal["json", "csv"]):
        if read(job_id).state != "completed":
            raise HTTPException(409, "Report becomes available after a successful experiment")
        return FileResponse(jobs.directory(job_id) / f"report.{kind}",
                            media_type="application/json" if kind == "json" else "text/csv",
                            filename=f"stockmesh-simulation-{job_id.hex}.{kind}")

    return router
