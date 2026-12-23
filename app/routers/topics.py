from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import EDIT, READ, audit
from ..jobs import create_job, run_job
from ..models import PILLARS, TOPIC_STATUSES, Topic, User
from ..providers import get_text_provider
from ..scoring import clamp_scores, total_score

router = APIRouter(prefix="/api/topics", tags=["topics"])

MANUAL_STATUSES = {"Discovered", "Shortlisted", "Selected", "Rejected", "Archived"}


class TopicOut(BaseModel):
    id: int
    title: str
    pillar: str
    summary: str
    rationale: str
    scores: dict
    total_score: float
    status: str
    discovery_meta: dict
    created_at: datetime
    dossier_id: int | None = None
    script_id: int | None = None
    storyboard_id: int | None = None
    script_status: str | None = None  # set only once a script has at least one version
    research: dict | None = None


class TopicCreate(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    pillar: str
    summary: str = ""
    rationale: str = ""
    scores: dict = {}


class StatusIn(BaseModel):
    status: str


class ScoresIn(BaseModel):
    scores: dict


class DiscoverIn(BaseModel):
    pillar: str | None = None
    count: int = Field(default=5, ge=1, le=20)


def research_progress(t: Topic) -> dict | None:
    if not t.dossier:
        return None
    statuses = [c.status for c in t.dossier.claims]
    return {"sources": len(t.dossier.sources), "claims": len(statuses),
            "supported": sum(s in ("Supported", "Verified") for s in statuses), "verified": statuses.count("Verified")}


def topic_out(t: Topic) -> TopicOut:
    return TopicOut(
        id=t.id, title=t.title, pillar=t.pillar, summary=t.summary, rationale=t.rationale, scores=t.scores,
        total_score=t.total_score, status=t.status, discovery_meta=t.discovery_meta, created_at=t.created_at,
        dossier_id=t.dossier.id if t.dossier else None, script_id=t.script.id if t.script else None,
        storyboard_id=t.script.storyboard.id if t.script and t.script.storyboard else None,
        script_status=t.script.status if t.script and t.script.current_version else None,
        research=research_progress(t),
    )


def _check_pillar(p: str | None):
    if p is not None and p not in PILLARS:
        raise HTTPException(422, f"pillar must be one of {PILLARS}")


@router.get("/weights")
def weights(_: User = Depends(READ)):
    return {"weights": get_settings().score_weights, "pillars": PILLARS, "statuses": TOPIC_STATUSES}


@router.get("", response_model=list[TopicOut])
def list_topics(status: str | None = None, pillar: str | None = None, q: str | None = None,
                db: Session = Depends(get_db), _: User = Depends(READ)):
    stmt = select(Topic).order_by(Topic.total_score.desc(), Topic.id.desc())
    if status:
        stmt = stmt.where(Topic.status == status)
    if pillar:
        stmt = stmt.where(Topic.pillar == pillar)
    if q:
        stmt = stmt.where(Topic.title.ilike(f"%{q}%"))
    return [topic_out(t) for t in db.scalars(stmt).all()]


@router.post("", response_model=TopicOut, status_code=201)
def create_topic(body: TopicCreate, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    _check_pillar(body.pillar)
    scores = clamp_scores(body.scores)
    t = Topic(title=body.title.strip(), pillar=body.pillar, summary=body.summary, rationale=body.rationale,
              scores=scores, total_score=total_score(scores), discovery_meta={"source": "manual"}, created_by=user.id)
    db.add(t)
    db.flush()
    audit(db, user, "topic.create", "topic", t.id)
    db.commit()
    return topic_out(t)


@router.post("/discover", status_code=202)
def discover(body: DiscoverIn, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    _check_pillar(body.pillar)
    job = create_job(db, "topic.discover", "channel", 1)
    pillar, count = body.pillar, body.count

    def work(db2: Session, j):
        provider = get_text_provider()
        existing = list(db2.scalars(select(Topic.title)))
        seen = {e.lower() for e in existing}
        created = 0
        for it in provider.suggest_topics(pillar, count, existing):
            title = str(it.get("title", "")).strip()
            if not title or title.lower() in seen:
                continue
            seen.add(title.lower())
            p = it.get("pillar") if it.get("pillar") in PILLARS else (pillar or PILLARS[0])
            scores = clamp_scores(it.get("scores", {}))
            db2.add(Topic(title=title, pillar=p, summary=str(it.get("summary", "")), rationale=str(it.get("rationale", "")),
                          scores=scores, total_score=total_score(scores),
                          discovery_meta={"provider": provider.name, "job_id": j.id}, created_by=user.id))
            created += 1
        audit(db2, user, "topic.discover", "topic", None, created=created, provider=provider.name)
        db2.commit()
        return {"created": created, "provider": provider.name}

    bg.add_task(run_job, job.id, work)
    return {"job_id": job.id}


@router.get("/{topic_id}", response_model=TopicOut)
def get_topic(topic_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    t = db.get(Topic, topic_id)
    if not t:
        raise HTTPException(404, "Topic not found")
    return topic_out(t)


@router.put("/{topic_id}/scores", response_model=TopicOut)
def set_scores(topic_id: int, body: ScoresIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    t = db.get(Topic, topic_id)
    if not t:
        raise HTTPException(404, "Topic not found")
    t.scores = clamp_scores(body.scores)
    t.total_score = total_score(t.scores)
    audit(db, user, "topic.rescore", "topic", t.id, total=t.total_score)
    db.commit()
    return topic_out(t)


@router.patch("/{topic_id}/status", response_model=TopicOut)
def set_status(topic_id: int, body: StatusIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    t = db.get(Topic, topic_id)
    if not t:
        raise HTTPException(404, "Topic not found")
    if body.status not in MANUAL_STATUSES:
        raise HTTPException(422, f"status must be one of {sorted(MANUAL_STATUSES)} (research statuses are system-managed)")
    if t.status in ("Researching", "ResearchCompleted") and body.status in ("Discovered", "Shortlisted", "Selected"):
        raise HTTPException(409, "Topic already in research; archive or reject it instead")
    old, t.status = t.status, body.status
    audit(db, user, "topic.status", "topic", t.id, old=old, new=body.status)
    db.commit()
    return topic_out(t)
