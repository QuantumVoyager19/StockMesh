import errno
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from stockmesh.simulation.evaluation import UNITS, evaluate, summarize
from stockmesh.simulation.studies import peak_memory, write_json
from stockmesh.simulation.twin import Cancelled
from stockmesh.simulation.world import Experiment, Scenario


JobState = Literal["queued", "running", "cancelling", "cancelled", "completed", "failed"]
TERMINAL = {"cancelled", "completed", "failed"}
WALL_SECONDS = 480


class Sensitivity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    factor: Literal["participation", "shops", "products", "freight_paise_per_km", "sourcing_radius_km",
                    "platform_fee_rate", "minimum_margin", "supplier_moq", "forecast_multiplier", "vehicle_capacity_packs"]
    value: Decimal = Field(allow_inf_nan=False, max_digits=16, decimal_places=4)


class Workload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    experiment: Experiment
    sensitivity: Sensitivity | None = None

    def experiments(self):
        options = [self.experiment]
        if self.sensitivity:
            settings = self.experiment.scenario.model_dump() | {self.sensitivity.factor: self.sensitivity.value}
            scenario = Scenario.model_validate(settings)
            options.append(Experiment.model_validate(self.experiment.model_dump() | {"scenario": scenario}))
        return options

    @model_validator(mode="after")
    def bounded_web_work(self):
        options = self.experiments()
        if any(option.replications > 8 or option.scenario.days > 30 or option.search_seconds > .5 for option in options):
            raise ValueError("Web experiments support at most eight replications, 30 days and .5 seconds per solver")
        if sum(
            option.scenario.days * option.scenario.shops * option.scenario.products * option.replications
            * (len(option.strategies) + (3 if option.ablations else 0))
            for option in options
        ) > 12_000:
            raise ValueError("Web experiment exceeds the bounded work budget")
        return self

    @property
    def total(self):
        return sum(option.scenario.days * option.replications * (
            len(option.strategies) + (3 if option.ablations else 0)) for option in self.experiments())


class JobStatus(BaseModel):
    id: UUID
    state: JobState
    completed_days: int = 0
    total_days: int
    current_run: str | None = None
    error: str | None = None


class JobBusy(RuntimeError):
    pass


def read_status(directory):
    return JobStatus.model_validate_json((directory / "status.json").read_text(encoding="utf-8"))


def save_status(directory, status, **changes):
    write_json(directory / "status.json", status.model_copy(update=changes).model_dump(mode="json"))


class ExperimentJobs:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.lock = Lock()
        self.child: subprocess.Popen | None = None
        self.worker_lock_file = None

    def directory(self, identifier: UUID):
        return self.root / identifier.hex

    def start(self, workload: Workload):
        with self.lock:
            if self.child is not None and self.child.poll() is None:
                raise JobBusy("An experiment is already running")
            self.root.mkdir(parents=True, exist_ok=True)
            lock_file = acquire_worker_lock(self.root / ".worker.lock")
            status = JobStatus(id=uuid4(), state="queued", total_days=workload.total)
            directory = self.directory(status.id)
            try:
                directory.mkdir(parents=True, mode=0o700)
                write_json(directory / "config.json", workload.model_dump(mode="json"))
                save_status(directory, status)
                keep = {"PATH", "PYTHONPATH", "PYTHONHOME", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG",
                        "LD_LIBRARY_PATH", "VIRTUAL_ENV", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
                environment = {key: value for key, value in os.environ.items() if key.upper() in keep}
                environment.update(PYTHONUTF8="1", STOCKMESH_SPATIAL_BACKEND="haversine",
                                   DATABASE_URL=f"sqlite:///{(directory / 'isolated-default.sqlite').as_posix()}")
                with (directory / "worker.log").open("wb") as log:
                    self.child = subprocess.Popen(
                        [sys.executable, "-m", "stockmesh.simulation.cli", "_worker", str(directory)],
                        env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                self.worker_lock_file = lock_file
            except Exception:
                release_worker_lock(lock_file)
                raise
            Thread(target=self._watch, args=(self.child, directory, lock_file), daemon=True).start()
            return status

    def _watch(self, child, directory, lock_file):
        try:
            try:
                child.wait(timeout=WALL_SECONDS + 20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            status = read_status(directory)
            if status.state not in TERMINAL:
                save_status(directory, status, state="failed", error="The experimental worker stopped before finishing")
        finally:
            release_worker_lock(lock_file)
            self.worker_lock_file = None

    def status(self, identifier):
        directory = self.directory(identifier)
        status = read_status(directory)
        if status.state not in TERMINAL and (directory / "cancel").exists():
            return status.model_copy(update={"state": "cancelling"})
        return status

    def cancel(self, identifier):
        status = self.status(identifier)
        if status.state not in TERMINAL:
            (self.directory(identifier) / "cancel").touch(exist_ok=True)
        return self.status(identifier)


def acquire_worker_lock(path):
    lock_file = path.open("a+b")
    if path.stat().st_size == 0:
        lock_file.write(b"\0")
        lock_file.flush()
    lock_file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        lock_file.close()
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise JobBusy("Another server worker is running an experiment") from error
        raise
    return lock_file


def release_worker_lock(lock_file):
    try:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def sensitivity_report(base, variant, setting):
    key = lambda row: (row["strategy"], row["seed"])
    paired = {key(row): row["metrics"] for row in base["runs"]}
    result = {}
    for strategy in variant["strategies"]:
        result[strategy] = {
            metric: summarize(
                row["metrics"][metric] - paired[key(row)][metric] for row in variant["runs"]
                if row["strategy"] == strategy and row["metrics"][metric] is not None and paired[key(row)][metric] is not None
            ) for metric in UNITS
        }
    return {"setting": setting.model_dump(mode="json"), "scenario": variant["config"]["scenario"],
            "summary": variant["summary"], "paired_differences": result, "runs": variant["runs"]}


def run_worker(directory, write_report):
    workload = Workload.model_validate_json((directory / "config.json").read_text(encoding="utf-8"))
    status = read_status(directory)
    completed, label = 0, None
    deadline = monotonic() + WALL_SECONDS

    def cancelled():
        if monotonic() > deadline:
            raise TimeoutError("Experiment reached its wall-clock limit")
        return (directory / "cancel").exists()

    def progress(done, total, name):
        nonlocal completed, label
        completed, label = offset + done, name
        save_status(directory, status, state="running", completed_days=completed, current_run=label)

    try:
        if cancelled():
            raise Cancelled("Experiment cancelled before replay")
        offset = 0
        primary, *alternate = workload.experiments()
        report = evaluate(primary, directory / "replay", cancelled=cancelled, progress=progress)
        if alternate:
            offset = completed
            variant = evaluate(alternate[0], directory / "sensitivity", cancelled=cancelled, progress=progress)
            report["sensitivity"] = sensitivity_report(report, variant, workload.sensitivity)
        if cancelled():
            raise Cancelled("Experiment cancelled before report publication")
        write_report(directory, report)
        save_status(directory, status, state="completed", completed_days=status.total_days)
    except Cancelled:
        save_status(directory, status, state="cancelled", completed_days=completed, current_run=label)
    except TimeoutError as error:
        save_status(directory, status, state="failed", completed_days=completed, error=str(error))
    except Exception:
        save_status(directory, status, state="failed", completed_days=completed,
                    error="Experiment validation or execution failed. See the local worker log.")
        raise
