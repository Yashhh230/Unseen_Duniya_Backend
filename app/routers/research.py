from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import EDIT, READ, audit
from ..jobs import create_job, run_job
from ..models import CLAIM_STATUSES, CLAIM_TYPES, ClaimSource, ResearchClaim, ResearchDossier, Source, Topic, User
from ..providers import get_text_provider

router = APIRouter(prefix="/api/research", tags=["research"])


class LinkIn(BaseModel):
    source_id: int
    stance: str = "supports"
    note: str = ""


class LinksIn(BaseModel):
    links: list[LinkIn]


class SourceIn(BaseModel):
    title: str = Field(min_length=2, max_length=400)
    url: str
    publisher: str = ""
    published_at: str = ""
    excerpt: str = ""
    notes: str = ""


class ClaimIn(BaseModel):
    text: str = Field(min_length=3)
    claim_type: str = "Fact"
    notes: str = ""


class ClaimPatch(BaseModel):
    text: str | None = None
    claim_type: str | None = None
    notes: str | None = None
    status: str | None = None  # only "Verified" / "Unverified" (human review)


def recompute(d: ResearchDossier):
    """Derive claim status from evidence links; keep human 'Verified' only while evidence still holds."""
    for c in d.claims:
        sup = sum(1 for l in c.links if l.stance == "supports")
        con = sum(1 for l in c.links if l.stance == "contradicts")
        if con and sup:
            c.status = "Conflicting"
        elif con:
            c.status = "Unsupported"
        elif sup:
            c.status = "Verified" if c.status == "Verified" else "Supported"
        else:
            c.status = "Unverified"
        base = {0: 0.0, 1: 0.5, 2: 0.75}.get(sup, 0.9)  # heuristic, not a probability
        c.confidence = round(base * (0.5 if con else 1.0), 2)
    complete = bool(d.claims) and all(c.status in ("Supported", "Verified") for c in d.claims)
    d.status = "Completed" if complete else "InProgress"
    t = d.topic
    if complete and t.status == "Researching":
        t.status = "ResearchCompleted"
    elif not complete and t.status == "ResearchCompleted":
        t.status = "Researching"


def claim_out(c: ResearchClaim) -> dict:
    return {
        "id": c.id, "text": c.text, "claim_type": c.claim_type, "status": c.status, "confidence": c.confidence,
        "origin": c.origin, "notes": c.notes,
        "links": [{"source_id": l.source_id, "stance": l.stance, "note": l.note} for l in c.links],
    }


def dossier_out(d: ResearchDossier) -> dict:
    return {
        "id": d.id, "topic_id": d.topic_id, "topic_title": d.topic.title, "status": d.status, "notes": d.notes,
        "sources": [
            {"id": s.id, "title": s.title, "url": s.url, "publisher": s.publisher, "published_at": s.published_at,
             "retrieved_at": s.retrieved_at, "excerpt": s.excerpt, "notes": s.notes}
            for s in d.sources
        ],
        "claims": [claim_out(c) for c in d.claims],
        "counts": {st: sum(1 for c in d.claims if c.status == st) for st in CLAIM_STATUSES},
    }


def _dossier(db: Session, did: int) -> ResearchDossier:
    d = db.get(ResearchDossier, did)
    if not d:
        raise HTTPException(404, "Dossier not found")
    return d


def _claim(db: Session, cid: int) -> ResearchClaim:
    c = db.get(ResearchClaim, cid)
    if not c:
        raise HTTPException(404, "Claim not found")
    return c


@router.post("/{topic_id}/start", status_code=202)
def start(topic_id: int, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    t = db.get(Topic, topic_id)
    if not t:
        raise HTTPException(404, "Topic not found")
    if t.status not in ("Selected", "Researching", "ResearchCompleted"):
        raise HTTPException(409, "Select the topic before starting research")
    d = t.dossier
    if d is None:
        d = ResearchDossier(topic_id=t.id)
        db.add(d)
        db.flush()
    if t.status == "Selected":
        t.status = "Researching"
    audit(db, user, "research.start", "dossier", d.id)
    db.commit()
    job = create_job(db, "research.propose_claims", "dossier", d.id)
    did = d.id

    def work(db2: Session, j):
        dossier = db2.get(ResearchDossier, did)
        provider = get_text_provider()
        have = {c.text.strip().lower() for c in dossier.claims}
        added = 0
        for it in provider.propose_claims({"title": dossier.topic.title, "summary": dossier.topic.summary}):
            text = str(it.get("text", "")).strip()
            if not text or text.lower() in have:
                continue
            ctype = it.get("claim_type") if it.get("claim_type") in CLAIM_TYPES else "Fact"
            db2.add(ResearchClaim(dossier_id=did, text=text, claim_type=ctype, origin="ai", status="Unverified"))
            added += 1
        db2.commit()
        return {"claims_added": added, "provider": provider.name}

    bg.add_task(run_job, job.id, work)
    return {"job_id": job.id, "dossier_id": did}


@router.get("/by-topic/{topic_id}")
def by_topic(topic_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    t = db.get(Topic, topic_id)
    if not t or not t.dossier:
        raise HTTPException(404, "No dossier for this topic")
    return dossier_out(t.dossier)


@router.get("/{dossier_id}")
def get_dossier(dossier_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    return dossier_out(_dossier(db, dossier_id))


@router.post("/{dossier_id}/sources", status_code=201)
def add_source(dossier_id: int, body: SourceIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    d = _dossier(db, dossier_id)
    u = urlparse(body.url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise HTTPException(422, "url must be a valid http(s) URL")
    s = Source(dossier_id=d.id, title=body.title.strip(), url=body.url.strip(), publisher=body.publisher,
               published_at=body.published_at, excerpt=body.excerpt, notes=body.notes)
    db.add(s)
    db.flush()
    audit(db, user, "source.add", "source", s.id, dossier=d.id)
    db.commit()
    return dossier_out(d)


@router.delete("/sources/{source_id}")
def delete_source(source_id: int, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    s = db.get(Source, source_id)
    if not s:
        raise HTTPException(404, "Source not found")
    d = s.dossier
    for l in db.query(ClaimSource).filter(ClaimSource.source_id == s.id).all():
        db.delete(l)
    db.delete(s)
    db.flush()
    db.refresh(d)
    recompute(d)
    audit(db, user, "source.delete", "source", source_id)
    db.commit()
    return dossier_out(d)


@router.post("/{dossier_id}/claims", status_code=201)
def add_claim(dossier_id: int, body: ClaimIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    d = _dossier(db, dossier_id)
    if body.claim_type not in CLAIM_TYPES:
        raise HTTPException(422, f"claim_type must be one of {CLAIM_TYPES}")
    c = ResearchClaim(dossier_id=d.id, text=body.text.strip(), claim_type=body.claim_type, notes=body.notes, origin="human")
    db.add(c)
    db.flush()
    db.refresh(d)
    recompute(d)
    audit(db, user, "claim.add", "claim", c.id)
    db.commit()
    return dossier_out(d)


@router.patch("/claims/{claim_id}")
def patch_claim(claim_id: int, body: ClaimPatch, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    c = _claim(db, claim_id)
    if body.text is not None:
        c.text = body.text.strip()
    if body.notes is not None:
        c.notes = body.notes
    if body.claim_type is not None:
        if body.claim_type not in CLAIM_TYPES:
            raise HTTPException(422, f"claim_type must be one of {CLAIM_TYPES}")
        c.claim_type = body.claim_type
    if body.status is not None:
        if body.status == "Verified":
            sup = any(l.stance == "supports" for l in c.links)
            con = any(l.stance == "contradicts" for l in c.links)
            if not sup or con:
                raise HTTPException(409, "Cannot mark Verified without supporting evidence and no contradicting evidence")
            c.status = "Verified"
        elif body.status == "Unverified":
            c.status = "Unverified"
        else:
            raise HTTPException(422, "status can only be set to Verified or Unverified; others are derived from evidence")
    d = c.dossier
    recompute(d)
    audit(db, user, "claim.update", "claim", c.id, status=c.status)
    db.commit()
    return dossier_out(d)


@router.delete("/claims/{claim_id}")
def delete_claim(claim_id: int, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    c = _claim(db, claim_id)
    d = c.dossier
    db.delete(c)
    db.flush()
    db.refresh(d)
    recompute(d)
    audit(db, user, "claim.delete", "claim", claim_id)
    db.commit()
    return dossier_out(d)


@router.put("/claims/{claim_id}/links")
def set_links(claim_id: int, body: LinksIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    c = _claim(db, claim_id)
    d = c.dossier
    ids = {s.id for s in d.sources}
    seen = set()
    for l in body.links:
        if l.source_id not in ids:
            raise HTTPException(422, f"source {l.source_id} is not in this dossier")
        if l.stance not in ("supports", "contradicts"):
            raise HTTPException(422, "stance must be supports or contradicts")
        if l.source_id in seen:
            raise HTTPException(422, "duplicate source in links")
        seen.add(l.source_id)
    c.links.clear()
    db.flush()
    for l in body.links:
        c.links.append(ClaimSource(source_id=l.source_id, stance=l.stance, note=l.note))
    db.flush()
    db.refresh(d)
    recompute(d)
    audit(db, user, "claim.links", "claim", c.id, links=len(body.links))
    db.commit()
    return dossier_out(d)


@router.post("/{dossier_id}/verify")
def verify(dossier_id: int, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    d = _dossier(db, dossier_id)
    recompute(d)
    audit(db, user, "research.verify", "dossier", d.id, status=d.status)
    db.commit()
    return dossier_out(d)
