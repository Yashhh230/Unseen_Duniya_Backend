"""Background job tracking (SRS FR-19, 6.4): persisted state, bounded retries with exponential backoff."""
import time
from typing import Callable

from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import WorkflowJob
from .providers import ProviderTransientError


def create_job(db: Session, kind: str, ref_type: str = "", ref_id: int | None = None) -> WorkflowJob:
    job = WorkflowJob(kind=kind, ref_type=ref_type, ref_id=ref_id)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def run_job(job_id: int, fn: Callable[[Session, WorkflowJob], dict | None], max_attempts: int = 3, base_delay: float = 1.0):
    """Run fn in its own session. Retries only transient provider errors; everything else fails the job."""
    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        job.status = "Running"
        db.commit()
        for attempt in range(1, max_attempts + 1):
            job = db.get(WorkflowJob, job_id)
            job.attempts = attempt
            db.commit()
            try:
                result = fn(db, job)
                job = db.get(WorkflowJob, job_id)
                job.status, job.progress, job.result, job.error = "Completed", 100, result or {}, ""
                db.commit()
                return
            except ProviderTransientError as e:
                db.rollback()
                job = db.get(WorkflowJob, job_id)
                job.error = f"Transient: {e}"
                if attempt == max_attempts:
                    job.status = "Failed"
                    db.commit()
                    return
                db.commit()
                time.sleep(base_delay * 2 ** (attempt - 1))
            except Exception as e:  # permanent failure: surface for user intervention
                db.rollback()
                job = db.get(WorkflowJob, job_id)
                job.status, job.error = "Failed", f"{type(e).__name__}: {e}"
                db.commit()
                return
