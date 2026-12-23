from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import READ, require_roles
from ..models import AuditLog, ResearchDossier, Script, Storyboard, Topic, User, VideoRender, WorkflowJob

router = APIRouter(prefix="/api", tags=["ops"])


def job_out(j: WorkflowJob) -> dict:
    return {"id": j.id, "kind": j.kind, "status": j.status, "progress": j.progress, "attempts": j.attempts,
            "ref_type": j.ref_type, "ref_id": j.ref_id, "result": j.result, "error": j.error,
            "created_at": j.created_at, "updated_at": j.updated_at}


def job_topic(db: Session, j: WorkflowJob) -> Topic | None:
    """The topic a job worked on, or None for channel-wide jobs and deleted rows."""
    model = {"dossier": ResearchDossier, "script": Script, "storyboard": Storyboard, "video": VideoRender}.get(j.ref_type)
    row = db.get(model, j.ref_id) if model and j.ref_id else None
    if isinstance(row, VideoRender):
        row = db.get(Storyboard, row.storyboard_id)
    if isinstance(row, Storyboard):
        row = row.script
    return row.topic if row else None


@router.get("/jobs/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    j = db.get(WorkflowJob, job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return job_out(j)


@router.get("/jobs")
def list_jobs(limit: int = 20, db: Session = Depends(get_db), _: User = Depends(READ)):
    rows = db.scalars(select(WorkflowJob).order_by(WorkflowJob.id.desc()).limit(min(limit, 100))).all()
    out = []
    for j in rows:
        t = job_topic(db, j)
        out.append({**job_out(j), "topic_id": t.id if t else None, "topic_title": t.title if t else None})
    return out


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), _: User = Depends(READ)):
    topics = dict(db.execute(select(Topic.status, func.count()).group_by(Topic.status)).all())
    scripts = dict(db.execute(select(Script.status, func.count()).group_by(Script.status)).all())
    pending = db.scalars(select(Script).where(Script.status == "WaitingForApproval")).all()
    failed = db.scalars(select(WorkflowJob).where(WorkflowJob.status == "Failed").order_by(WorkflowJob.id.desc()).limit(5)).all()
    return {
        "topics": topics, "scripts": scripts,
        "pending_approvals": [{"script_id": s.id, "topic_id": s.topic_id, "title": s.title or s.topic.title} for s in pending],
        "failed_jobs": [job_out(j) for j in failed],
    }


@router.get("/audit")
def audit_log(limit: int = 50, db: Session = Depends(get_db), _: User = Depends(require_roles("owner"))):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 200))).all()
    return [{"id": a.id, "user_id": a.user_id, "action": a.action, "entity": a.entity, "entity_id": a.entity_id,
             "detail": a.detail, "created_at": a.created_at} for a in rows]
