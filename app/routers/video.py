from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import PRODUCE, READ, audit
from ..jobs import create_job, run_job
from ..models import AIUsageCost, Asset, Scene, Storyboard, User, VideoRender, Voiceover
from ..providers import ProviderTransientError
from ..providers.tts import get_tts_provider
from ..render import ASPECTS, QUALITY, RenderError, SceneInput, render_video
from ..security import check_media_token, create_media_token
from ..storage import get_storage
from .assets import _require_ready_storyboard

router = APIRouter(prefix="/api", tags=["video"])


class SpeakIn(BaseModel):
    only_missing: bool = True


class RenderIn(BaseModel):
    storyboard_id: int
    aspect_ratio: str = "16:9"
    quality: str = "full"


def _sb(db: Session, sid: int) -> Storyboard:
    sb = db.get(Storyboard, sid)
    if not sb:
        raise HTTPException(404, "Storyboard not found")
    return sb


def vo_out(v: Voiceover, scene: Scene) -> dict:
    return {"id": v.id, "scene_id": v.scene_id, "status": v.status, "provider": v.provider, "model": v.model, "voice": v.voice,
            "duration_sec": v.duration_sec, "error": v.error, "outdated": v.status == "Ready" and v.text != scene.narration_hi}


def render_out(r: VideoRender) -> dict:
    return {"id": r.id, "storyboard_id": r.storyboard_id, "aspect_ratio": r.aspect_ratio, "quality": r.quality, "status": r.status,
            "width": r.width, "height": r.height, "fps": r.fps, "duration_sec": r.duration_sec, "size_bytes": r.size_bytes,
            "script_version": r.script_version, "qa": r.qa, "error": r.error, "created_at": r.created_at}


# ---------------- voiceover ----------------

TTS_WORKERS = 5  # parallel provider calls; DB writes stay on the job's own thread


def _speak(db: Session, job, voiceover_ids: list[int]) -> dict:
    """Idempotent: finished, unchanged takes are skipped, so a retry resumes where it stopped."""
    provider = get_tts_provider()
    ready = failed = 0
    todo: list[tuple[int, str, float]] = []
    for vid in voiceover_ids:
        v = db.get(Voiceover, vid)
        if v is None:
            continue
        scene = v.scene
        if v.status == "Ready" and v.text == scene.narration_hi:
            ready += 1
            continue
        v.status, v.error = "Generating", ""
        todo.append((vid, scene.narration_hi, scene.duration_sec))
    db.commit()

    transient: ProviderTransientError | None = None
    with ThreadPoolExecutor(max_workers=TTS_WORKERS) as ex:
        futures = {ex.submit(provider.synthesize, text, dur): (vid, text) for vid, text, dur in todo}
        for n, fut in enumerate(as_completed(futures), start=1):
            vid, text = futures[fut]
            v = db.get(Voiceover, vid)
            scene = v.scene
            try:
                res = fut.result()
            except ProviderTransientError as e:
                v.status = "Pending"
                transient = transient or e
                db.commit()
                continue
            except Exception as e:  # noqa: BLE001
                v.status, v.error = "Failed", f"{type(e).__name__}: {e}"[:1000]
                failed += 1
                db.commit()
                continue
            v.storage_key = get_storage().put(f"audio/{v.id}.wav", res.data)
            v.mime, v.duration_sec, v.model, v.voice, v.provider = res.mime, res.duration_sec, res.model, res.voice, provider.name
            v.text, v.status = text, "Ready"
            db.add(AIUsageCost(job_id=job.id, topic_id=scene.storyboard.script.topic_id, provider=provider.name, model=res.model,
                               kind="tts", units=1, cost=provider.cost_usd_per_scene, estimated=True))
            ready += 1
            job.progress = int(n / len(todo) * 100)
            db.commit()
    if transient:
        raise transient  # run_job retries; finished scenes are skipped next time
    return {"ready": ready, "failed": failed, "provider": provider.name}


def _queue_voiceovers(db: Session, scenes: list[Scene]) -> list[int]:
    ids = []
    for sc in scenes:
        if not sc.narration_hi.strip():
            continue
        v = sc.voiceover
        if v is None:
            v = Voiceover(scene_id=sc.id)
            db.add(v)
        if v.status != "Ready" or v.text != sc.narration_hi:
            v.status = "Pending"
        db.flush()
        ids.append(v.id)
    return ids


@router.post("/storyboards/{storyboard_id}/voiceover", status_code=202)
def voiceover_storyboard(storyboard_id: int, bg: BackgroundTasks, body: SpeakIn | None = None, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    sb = _sb(db, storyboard_id)
    _require_ready_storyboard(sb)
    only_missing = body.only_missing if body else True
    scenes = [s for s in sb.scenes if not (only_missing and s.voiceover and s.voiceover.status == "Ready" and s.voiceover.text == s.narration_hi)]
    if not scenes:
        raise HTTPException(409, "Every scene already has up-to-date narration")
    if not only_missing:
        for s in scenes:
            if s.voiceover:
                s.voiceover.status = "Pending"
    ids = _queue_voiceovers(db, scenes)
    if not ids:
        raise HTTPException(409, "No scene has narration text")
    audit(db, user, "voiceover.generate", "storyboard", sb.id, scenes=len(ids))
    db.commit()
    job = create_job(db, "voiceover.generate", "storyboard", sb.id)
    bg.add_task(run_job, job.id, lambda db2, j: _speak(db2, j, ids))
    return {"job_id": job.id}


@router.post("/scenes/{scene_id}/voiceover", status_code=202)
def voiceover_scene(scene_id: int, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    sc = db.get(Scene, scene_id)
    if not sc:
        raise HTTPException(404, "Scene not found")
    _require_ready_storyboard(sc.storyboard)
    if sc.voiceover:
        sc.voiceover.status = "Pending"
    ids = _queue_voiceovers(db, [sc])
    if not ids:
        raise HTTPException(409, "Scene has no narration text")
    audit(db, user, "voiceover.regenerate", "scene", sc.id)
    db.commit()
    job = create_job(db, "voiceover.generate", "storyboard", sc.storyboard_id)
    bg.add_task(run_job, job.id, lambda db2, j: _speak(db2, j, ids))
    return {"job_id": job.id}


@router.get("/storyboards/{storyboard_id}/voiceovers")
def list_voiceovers(storyboard_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    sb = _sb(db, storyboard_id)
    return [vo_out(s.voiceover, s) for s in sb.scenes if s.voiceover]


@router.get("/voiceovers/{voiceover_id}/file")
def voiceover_file(voiceover_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    v = db.get(Voiceover, voiceover_id)
    if not v or v.status != "Ready" or not v.storage_key:
        raise HTTPException(404, "No audio")
    return Response(get_storage().get(v.storage_key), media_type=v.mime, headers={"X-Content-Type-Options": "nosniff"})


# ---------------- render ----------------

def _gather(db: Session, sb: Storyboard, aspect: str):
    """Collect inputs and everything that is missing, so the user gets one clear list."""
    inputs, missing = [], []
    for sc in sb.scenes:
        problems = []
        img = next((a for a in sc.assets if a.aspect_ratio == aspect and a.selected and a.status == "Ready"), None)
        if img is None and get_settings().render_style != "cartoon":
            problems.append(f"no selected {aspect} image" if sc.asset_type in ("ai_image", "ai_video")
                            else f"asset type '{sc.asset_type}' has no image yet (importing footage is not built; switch the scene to ai_image)")
        v = sc.voiceover
        if v is None or v.status != "Ready":
            problems.append("no narration audio")
        elif v.text != sc.narration_hi:
            problems.append("narration changed since the audio was made")
        if problems:
            missing.append({"scene": sc.position, "heading": sc.heading, "problems": problems})
        else:
            inputs.append((img, v, sc))
    return inputs, missing


def _do_render(db: Session, job, render_id: int) -> dict:
    r = db.get(VideoRender, render_id)
    r.status = "Rendering"
    db.commit()
    try:
        sb = db.get(Storyboard, r.storyboard_id)
        inputs, missing = _gather(db, sb, r.aspect_ratio)
        if missing:
            raise RenderError(f"Inputs changed before render: {missing}")
        st = get_storage()
        scenes = [SceneInput(st.get(img.storage_key) if img else None, "png" if img and img.mime == "image/png" else "jpg",
                             st.get(v.storage_key), v.duration_sec, sc.narration_hi, sc.visual_prompt) for img, v, sc in inputs]

        def progress(p: int):
            job.progress = p
            db.commit()

        data, info = render_video(scenes, r.aspect_ratio, r.quality, progress, get_settings().render_style)
        r.storage_key = st.put(f"videos/{r.id}.mp4", data)
        r.width, r.height, r.fps, r.duration_sec, r.qa = info["width"], info["height"], info["fps"], info["duration_sec"], info["qa"]
        r.size_bytes, r.status, r.error = len(data), "Ready", ""
        db.commit()
        return {"render_id": r.id, "duration_sec": round(r.duration_sec, 1), "size_mb": round(len(data) / 1e6, 2)}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        r = db.get(VideoRender, render_id)
        r.status, r.error = "Failed", f"{type(e).__name__}: {e}"[:2000]
        db.commit()
        raise


@router.post("/videos/render", status_code=202)
def start_render(body: RenderIn, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    sb = _sb(db, body.storyboard_id)
    _require_ready_storyboard(sb)
    if body.aspect_ratio not in ASPECTS:
        raise HTTPException(422, f"aspect_ratio must be one of {list(ASPECTS)}")
    if body.quality not in QUALITY:
        raise HTTPException(422, f"quality must be one of {list(QUALITY)}")
    _, missing = _gather(db, sb, body.aspect_ratio)
    if missing:
        raise HTTPException(409, {"message": f"{len(missing)} scene(s) are not ready to render", "missing": missing})
    r = VideoRender(storyboard_id=sb.id, aspect_ratio=body.aspect_ratio, quality=body.quality, script_version=sb.script_version, created_by=user.id)
    db.add(r)
    db.flush()
    audit(db, user, "video.render", "video", r.id, aspect=r.aspect_ratio, quality=r.quality)
    db.commit()
    job = create_job(db, "video.render", "video", r.id)
    rid = r.id
    bg.add_task(run_job, job.id, lambda db2, j: _do_render(db2, j, rid), 1)  # no blind retry of a multi-minute render
    return {"job_id": job.id, "render_id": rid}


@router.get("/storyboards/{storyboard_id}/videos")
def list_videos(storyboard_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    rows = db.scalars(select(VideoRender).where(VideoRender.storyboard_id == storyboard_id).order_by(VideoRender.id.desc())).all()
    return [render_out(r) for r in rows]


@router.get("/videos/{video_id}")
def get_video(video_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    r = db.get(VideoRender, video_id)
    if not r:
        raise HTTPException(404, "Video not found")
    return render_out(r)


@router.post("/videos/{video_id}/play-url")
def play_url(video_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    r = db.get(VideoRender, video_id)
    if not r or r.status != "Ready":
        raise HTTPException(404, "Video not ready")
    return {"url": f"/api/videos/{video_id}/stream?t={create_media_token(video_id)}", "expires_minutes": 10}


@router.get("/videos/{video_id}/stream")
def stream(video_id: int, t: str, download: bool = False, db: Session = Depends(get_db)):
    if not check_media_token(t, video_id):
        raise HTTPException(401, "Invalid or expired link")
    r = db.get(VideoRender, video_id)
    if not r or r.status != "Ready" or not r.storage_key:
        raise HTTPException(404, "Video not ready")
    return FileResponse(get_storage().local_path(r.storage_key), media_type="video/mp4", filename=f"duniya-unseen-{video_id}.mp4" if download else None,
                        headers={"X-Content-Type-Options": "nosniff"})
