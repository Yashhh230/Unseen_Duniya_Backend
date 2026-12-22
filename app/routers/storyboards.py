from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import APPROVE, EDIT, READ, audit
from ..jobs import create_job, run_job
from ..models import ASSET_TYPES, Scene, Script, Storyboard, Topic, User, now
from ..providers import get_text_provider
from ..scriptutil import est_seconds
from ..storage import purge_scene_files

router = APIRouter(prefix="/api/storyboards", tags=["storyboards"])


class GenerateIn(BaseModel):
    script_id: int
    replace: bool = False


class ScenePatch(BaseModel):
    heading: str | None = None
    narration_hi: str | None = None
    duration_sec: int | None = None
    visual_prompt: str | None = None
    camera_movement: str | None = None
    lighting: str | None = None
    asset_type: str | None = None
    claim_ids: list[int] | None = None
    realistic_depiction: bool | None = None
    notes: str | None = None


class ReorderIn(BaseModel):
    scene_ids: list[int]


def _sb(db: Session, sid: int) -> Storyboard:
    sb = db.get(Storyboard, sid)
    if not sb:
        raise HTTPException(404, "Storyboard not found")
    return sb


def _scene(db: Session, scid: int) -> Scene:
    s = db.get(Scene, scid)
    if not s:
        raise HTTPException(404, "Scene not found")
    return s


def _claims(sb: Storyboard) -> dict:
    d = sb.script.topic.dossier
    return {c.id: c for c in d.claims} if d else {}


def _stale(sb: Storyboard) -> bool:
    s = sb.script
    return s.status != "Approved" or s.approved_version != sb.script_version


def _renumber(sb: Storyboard):
    for i, sc in enumerate(sorted(sb.scenes, key=lambda x: x.position), start=1):
        sc.position = i


def _reset_approval(sb: Storyboard):
    sb.status, sb.approved_by, sb.approved_at = "Draft", None, None


def sb_out(sb: Storyboard) -> dict:
    cm = _claims(sb)
    cited = sorted({cid for sc in sb.scenes for cid in sc.claim_ids})
    return {
        "id": sb.id, "script_id": sb.script_id, "topic_id": sb.script.topic_id, "topic_title": sb.script.topic.title,
        "script_version": sb.script_version, "stale": _stale(sb), "status": sb.status, "approved_at": sb.approved_at,
        "total_duration_sec": sum(sc.duration_sec for sc in sb.scenes),
        "scenes": [
            {"id": sc.id, "position": sc.position, "heading": sc.heading, "narration_hi": sc.narration_hi,
             "duration_sec": sc.duration_sec, "visual_prompt": sc.visual_prompt, "camera_movement": sc.camera_movement,
             "lighting": sc.lighting, "asset_type": sc.asset_type, "claim_ids": sc.claim_ids,
             "realistic_depiction": sc.realistic_depiction, "notes": sc.notes}
            for sc in sorted(sb.scenes, key=lambda x: x.position)
        ],
        "claims": {str(i): {"text": cm[i].text, "status": cm[i].status} for i in cited if i in cm},
        "asset_types": ASSET_TYPES,
    }


@router.post("/generate", status_code=202)
def generate(body: GenerateIn, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    s = db.get(Script, body.script_id)
    if not s:
        raise HTTPException(404, "Script not found")
    if s.status != "Approved" or s.approved_version is None:
        raise HTTPException(409, "Approve the script before building a storyboard")
    if s.storyboard and s.storyboard.scenes and not body.replace:
        raise HTTPException(409, "A storyboard already exists. Pass replace=true to discard it and regenerate.")
    audit(db, user, "storyboard.generate", "script", s.id, version=s.approved_version)
    db.commit()
    job = create_job(db, "storyboard.generate", "script", s.id)
    sid, version = s.id, s.approved_version

    def work(db2: Session, j):
        script = db2.get(Script, sid)
        if script.status != "Approved" or script.approved_version != version:
            raise RuntimeError("Script changed while the job was queued")
        content = next(v.content for v in script.versions if v.version_no == version)
        allowed = {cid for sec in content["sections"] for cid in sec.get("claim_ids", [])}
        provider = get_text_provider()
        raw = provider.generate_storyboard({"title": script.topic.title}, {"hook": content.get("hook", ""), "sections": content["sections"]})
        if not raw:
            raise RuntimeError("Provider returned no scenes")
        sb = script.storyboard
        if sb is None:
            sb = Storyboard(script_id=script.id, script_version=version)
            db2.add(sb)
            db2.flush()
        else:
            for old in list(sb.scenes):
                purge_scene_files(old)
                db2.delete(old)
            db2.flush()
        sb.script_version, sb.status, sb.approved_by, sb.approved_at = version, "Draft", None, None
        for i, it in enumerate(raw, start=1):
            narr = str(it.get("narration_hi", "")).strip()
            db2.add(Scene(
                storyboard_id=sb.id, position=i, heading=str(it.get("heading", ""))[:300], narration_hi=narr,
                duration_sec=est_seconds(narr), visual_prompt=str(it.get("visual_prompt", "")).strip(),
                camera_movement=str(it.get("camera_movement", ""))[:120], lighting=str(it.get("lighting", ""))[:120],
                asset_type=it.get("asset_type") if it.get("asset_type") in ASSET_TYPES else "ai_image",
                claim_ids=[int(c) for c in (it.get("claim_ids") or []) if int(c) in allowed],
                realistic_depiction=bool(it.get("realistic_depiction", False)),
            ))
        db2.commit()
        return {"scenes": len(raw), "provider": provider.name, "storyboard_id": sb.id}

    bg.add_task(run_job, job.id, work)
    return {"job_id": job.id, "script_id": s.id}


@router.get("/by-script/{script_id}")
def by_script(script_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    s = db.get(Script, script_id)
    if not s or not s.storyboard:
        raise HTTPException(404, "No storyboard for this script")
    return sb_out(s.storyboard)


@router.get("/by-topic/{topic_id}")
def by_topic(topic_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    t = db.get(Topic, topic_id)
    if not t or not t.script or not t.script.storyboard:
        raise HTTPException(404, "No storyboard for this topic")
    return sb_out(t.script.storyboard)


@router.get("/{storyboard_id}")
def get_sb(storyboard_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    return sb_out(_sb(db, storyboard_id))


@router.put("/scenes/{scene_id}")
def update_scene(scene_id: int, body: ScenePatch, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    sc = _scene(db, scene_id)
    sb = sc.storyboard
    data = body.model_dump(exclude_unset=True)
    if "asset_type" in data and data["asset_type"] not in ASSET_TYPES:
        raise HTTPException(422, f"asset_type must be one of {ASSET_TYPES}")
    if "duration_sec" in data and not (1 <= data["duration_sec"] <= 120):
        raise HTTPException(422, "duration_sec must be 1-120")
    if "claim_ids" in data:
        bad = [i for i in data["claim_ids"] if i not in _claims(sb)]
        if bad:
            raise HTTPException(422, f"unknown claim ids {bad}")
    for k, v in data.items():
        setattr(sc, k, v)
    _reset_approval(sb)
    audit(db, user, "scene.update", "scene", sc.id, fields=sorted(data))
    db.commit()
    return sb_out(sb)


@router.post("/{storyboard_id}/scenes", status_code=201)
def add_scene(storyboard_id: int, after_position: int | None = None, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    sb = _sb(db, storyboard_id)
    pos = (after_position if after_position is not None else len(sb.scenes)) + 1
    for sc in sb.scenes:
        if sc.position >= pos:
            sc.position += 1
    new = Scene(storyboard_id=sb.id, position=pos, heading="New scene", duration_sec=5, asset_type="ai_image")
    db.add(new)
    db.flush()
    db.refresh(sb)
    _renumber(sb)
    _reset_approval(sb)
    audit(db, user, "scene.add", "scene", new.id)
    db.commit()
    return sb_out(sb)


@router.delete("/scenes/{scene_id}")
def delete_scene(scene_id: int, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    sc = _scene(db, scene_id)
    sb = sc.storyboard
    if len(sb.scenes) <= 1:
        raise HTTPException(409, "A storyboard needs at least one scene")
    purge_scene_files(sc)
    db.delete(sc)
    db.flush()
    db.refresh(sb)
    _renumber(sb)
    _reset_approval(sb)
    audit(db, user, "scene.delete", "scene", scene_id)
    db.commit()
    return sb_out(sb)


@router.post("/{storyboard_id}/reorder")
def reorder(storyboard_id: int, body: ReorderIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    sb = _sb(db, storyboard_id)
    if sorted(body.scene_ids) != sorted(s.id for s in sb.scenes):
        raise HTTPException(422, "scene_ids must list every scene exactly once")
    by_id = {s.id: s for s in sb.scenes}
    for i, sid in enumerate(body.scene_ids, start=1):
        by_id[sid].position = i
    _reset_approval(sb)
    audit(db, user, "storyboard.reorder", "storyboard", sb.id)
    db.commit()
    db.refresh(sb)
    return sb_out(sb)


@router.post("/{storyboard_id}/approve")
def approve(storyboard_id: int, db: Session = Depends(get_db), user: User = Depends(APPROVE)):
    sb = _sb(db, storyboard_id)
    if _stale(sb):
        raise HTTPException(409, "Storyboard was built from an older script version. Regenerate it from the approved script.")
    empty = [s.position for s in sb.scenes if not s.visual_prompt.strip() or not s.narration_hi.strip()]
    if empty:
        raise HTTPException(409, {"message": "Scenes need narration and a visual prompt", "scene_positions": empty})
    sb.status, sb.approved_by, sb.approved_at = "Approved", user.id, now()
    audit(db, user, "storyboard.approve", "storyboard", sb.id)
    db.commit()
    return sb_out(sb)
