import random
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import EDIT, PRODUCE, READ, audit
from ..jobs import create_job, run_job
from ..models import ASPECT_RATIOS, AIUsageCost, Asset, Scene, Storyboard, Topic, User, now
from ..providers import ProviderTransientError
from ..providers.image import get_image_provider
from ..storage import get_storage

router = APIRouter(prefix="/api", tags=["assets"])

IMAGE_SCENE_TYPES = ("ai_image", "ai_video")  # ai_video scenes get an image as keyframe/reference
ACTIVE = ("Pending", "Generating")


class GenIn(BaseModel):
    count: int = Field(default=1, ge=1, le=4)
    prompt: str | None = None
    aspect_ratio: str = "16:9"


class VariationIn(BaseModel):
    prompt: str | None = None


class BatchIn(BaseModel):
    aspect_ratio: str = "16:9"
    only_missing: bool = True


class StyleIn(BaseModel):
    style_guide: str = Field(max_length=2000)


def _month_start() -> datetime:
    n = datetime.now(timezone.utc)
    return n.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_spend(db: Session) -> float:
    return float(db.scalar(select(func.coalesce(func.sum(AIUsageCost.cost), 0.0)).where(AIUsageCost.created_at >= _month_start())) or 0.0)


def _provider():
    try:
        return get_image_provider()
    except RuntimeError as e:  # e.g. missing API key
        raise HTTPException(503, f"Image provider not configured: {e}")


def _est_cost_per_image() -> float:
    return _provider().cost_usd


def _check_budget(db: Session, images: int):
    est = images * _est_cost_per_image()
    spent, budget = month_spend(db), get_settings().monthly_budget_usd
    if spent + est > budget:
        raise HTTPException(409, {"message": f"Monthly budget exceeded: spent ${spent:.2f} + estimated ${est:.2f} > ${budget:.2f}",
                                  "spent": spent, "estimated": est, "budget": budget})


def _check_aspect(a: str):
    if a not in ASPECT_RATIOS:
        raise HTTPException(422, f"aspect_ratio must be one of {ASPECT_RATIOS}")


def _stale(sb: Storyboard) -> bool:
    s = sb.script
    return s.status != "Approved" or s.approved_version != sb.script_version


def _require_ready_storyboard(sb: Storyboard):
    if sb.status != "Approved":
        raise HTTPException(409, "Approve the storyboard before generating visuals")
    if _stale(sb):
        raise HTTPException(409, "Storyboard is stale (script changed). Regenerate and re-approve it first.")


def _full_prompt(sb: Storyboard, prompt: str) -> str:
    style = (sb.style_guide or "").strip()
    return f"{prompt.strip()}\n\nStyle: {style}" if style else prompt.strip()


def asset_out(a: Asset) -> dict:
    return {
        "id": a.id, "scene_id": a.scene_id, "parent_asset_id": a.parent_asset_id, "status": a.status,
        "prompt": a.prompt, "full_prompt": a.full_prompt, "aspect_ratio": a.aspect_ratio, "provider": a.provider,
        "model": a.model, "mime": a.mime, "width": a.width, "height": a.height, "seed": a.seed, "selected": a.selected,
        "cost_usd": a.cost_usd, "error": a.error, "provenance": a.provenance, "created_at": a.created_at,
    }


def _queue(db: Session, scene: Scene, count: int, prompt: str, aspect: str, parent_id: int | None, user: User) -> list[Asset]:
    sb = scene.storyboard
    if not prompt.strip():
        raise HTTPException(422, "Scene has no visual prompt")
    provider = _provider()
    out = []
    for _ in range(count):
        a = Asset(scene_id=scene.id, parent_asset_id=parent_id, status="Pending", prompt=prompt.strip(),
                  full_prompt=_full_prompt(sb, prompt), aspect_ratio=aspect, provider=provider.name,
                  seed=random.randint(1, 2**31 - 1), created_by=user.id)
        db.add(a)
        out.append(a)
    db.flush()
    return out


def _start_job(db: Session, bg: BackgroundTasks, assets: list[Asset], kind: str, ref_id: int):
    ids = [a.id for a in assets]
    job = create_job(db, kind, "storyboard", ref_id)
    bg.add_task(run_job, job.id, lambda db2, j: _render(db2, j, ids))
    return job


def _render(db: Session, job, asset_ids: list[int]) -> dict:
    """Idempotent: skips finished assets, so a retry after a transient error resumes where it stopped (SRS 6.4)."""
    provider = get_image_provider()
    ready = failed = 0
    for i, aid in enumerate(asset_ids, start=1):
        a = db.get(Asset, aid)
        if a is None or a.status == "Cancelled":
            continue
        if a.status == "Ready":  # finished before a retry
            ready += 1
            continue
        a.status, a.error = "Generating", ""
        db.commit()
        try:
            res = provider.generate(a.full_prompt, a.aspect_ratio, a.seed)
        except ProviderTransientError:
            a.status = "Pending"
            db.commit()
            raise
        except Exception as e:
            a.status, a.error = "Failed", f"{type(e).__name__}: {e}"[:1000]
            failed += 1
            db.commit()
            continue
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg"}.get(res.mime, "bin")
        a.storage_key = get_storage().put(f"images/{a.id}.{ext}", res.data)
        a.mime, a.width, a.height, a.model, a.provider_request_id = res.mime, res.width, res.height, res.model, res.request_id
        a.cost_usd = provider.cost_usd
        a.status = "Ready"
        scene = a.scene
        a.provenance = {
            "synthetic": True, "generator": f"{provider.name}:{res.model}", "prompt": a.full_prompt,
            "disclosure_review": bool(scene.realistic_depiction), "license": "Generated; check provider terms",
        }
        topic_id = scene.storyboard.script.topic_id
        db.add(AIUsageCost(asset_id=a.id, job_id=job.id, topic_id=topic_id, provider=provider.name, model=res.model,
                           units=1, cost=provider.cost_usd, estimated=True))
        has_pick = db.scalar(select(Asset.id).where(Asset.scene_id == a.scene_id, Asset.aspect_ratio == a.aspect_ratio,
                                                    Asset.selected.is_(True), Asset.status == "Ready", Asset.id != a.id))
        if not has_pick:
            a.selected = True
        ready += 1
        job.progress = int(i / len(asset_ids) * 100)
        db.commit()
    return {"ready": ready, "failed": failed, "provider": provider.name}


def _scene(db: Session, scene_id: int) -> Scene:
    s = db.get(Scene, scene_id)
    if not s:
        raise HTTPException(404, "Scene not found")
    return s


def _asset(db: Session, aid: int) -> Asset:
    a = db.get(Asset, aid)
    if not a:
        raise HTTPException(404, "Asset not found")
    return a


@router.post("/scenes/{scene_id}/generate-assets", status_code=202)
def generate_for_scene(scene_id: int, body: GenIn, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    sc = _scene(db, scene_id)
    _require_ready_storyboard(sc.storyboard)
    _check_aspect(body.aspect_ratio)
    if sc.asset_type not in IMAGE_SCENE_TYPES:
        raise HTTPException(409, f"Scene asset type is '{sc.asset_type}'. Change it to ai_image to generate an image.")
    _check_budget(db, body.count)
    assets = _queue(db, sc, body.count, body.prompt or sc.visual_prompt, body.aspect_ratio, None, user)
    audit(db, user, "asset.generate", "scene", sc.id, count=body.count, aspect=body.aspect_ratio)
    db.commit()
    job = _start_job(db, bg, assets, "asset.image", sc.storyboard_id)
    return {"job_id": job.id, "asset_ids": [a.id for a in assets]}


@router.post("/storyboards/{storyboard_id}/generate-assets", status_code=202)
def generate_for_storyboard(storyboard_id: int, body: BatchIn, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    sb = db.get(Storyboard, storyboard_id)
    if not sb:
        raise HTTPException(404, "Storyboard not found")
    _require_ready_storyboard(sb)
    _check_aspect(body.aspect_ratio)
    todo = []
    for sc in sb.scenes:
        if sc.asset_type not in IMAGE_SCENE_TYPES:
            continue
        has = any(a.aspect_ratio == body.aspect_ratio and (a.status in ACTIVE or (a.status == "Ready" and a.selected)) for a in sc.assets)
        if body.only_missing and has:
            continue
        todo.append(sc)
    if not todo:
        raise HTTPException(409, "Nothing to generate: every eligible scene already has a visual")
    _check_budget(db, len(todo))
    assets = []
    for sc in todo:
        if sc.visual_prompt.strip():
            assets += _queue(db, sc, 1, sc.visual_prompt, body.aspect_ratio, None, user)
    if not assets:
        raise HTTPException(409, "No scene has a visual prompt")
    audit(db, user, "asset.generate_batch", "storyboard", sb.id, scenes=len(assets))
    db.commit()
    job = _start_job(db, bg, assets, "asset.image_batch", sb.id)
    return {"job_id": job.id, "asset_ids": [a.id for a in assets]}


@router.get("/storyboards/{storyboard_id}/assets")
def list_assets(storyboard_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    sb = db.get(Storyboard, storyboard_id)
    if not sb:
        raise HTTPException(404, "Storyboard not found")
    prov = _provider()
    return {
        "style_guide": sb.style_guide, "provider": prov.name, "est_cost_per_image": prov.cost_usd,
        "month_spend": month_spend(db), "monthly_budget": get_settings().monthly_budget_usd,
        "assets": [asset_out(a) for sc in sb.scenes for a in sc.assets if a.status != "Cancelled"],
    }


@router.put("/storyboards/{storyboard_id}/style")
def set_style(storyboard_id: int, body: StyleIn, db: Session = Depends(get_db), user: User = Depends(EDIT)):
    sb = db.get(Storyboard, storyboard_id)
    if not sb:
        raise HTTPException(404, "Storyboard not found")
    sb.style_guide = body.style_guide.strip()
    audit(db, user, "storyboard.style", "storyboard", sb.id)
    db.commit()
    return {"style_guide": sb.style_guide}


@router.get("/assets/{asset_id}/file")
def asset_file(asset_id: int, db: Session = Depends(get_db), _: User = Depends(READ)):
    a = _asset(db, asset_id)
    if a.status != "Ready" or not a.storage_key:
        raise HTTPException(404, "Asset has no file")
    return Response(
        get_storage().get(a.storage_key), media_type=a.mime,
        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                 "Cache-Control": "private, max-age=3600"},
    )


@router.post("/assets/{asset_id}/select")
def select_asset(asset_id: int, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    a = _asset(db, asset_id)
    if a.status != "Ready":
        raise HTTPException(409, "Only a Ready asset can be selected")
    for s in db.scalars(select(Asset).where(Asset.scene_id == a.scene_id, Asset.aspect_ratio == a.aspect_ratio, Asset.selected.is_(True))):
        s.selected = False
    a.selected = True
    audit(db, user, "asset.select", "asset", a.id)
    db.commit()
    return asset_out(a)


@router.post("/assets/{asset_id}/variation", status_code=202)
def variation(asset_id: int, bg: BackgroundTasks, body: VariationIn | None = None, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    parent = _asset(db, asset_id)
    sc = parent.scene
    _require_ready_storyboard(sc.storyboard)
    _check_budget(db, 1)
    prompt = (body.prompt if body and body.prompt else None) or parent.prompt
    assets = _queue(db, sc, 1, prompt, parent.aspect_ratio, parent.id, user)
    audit(db, user, "asset.variation", "asset", parent.id)
    db.commit()
    job = _start_job(db, bg, assets, "asset.image", sc.storyboard_id)
    return {"job_id": job.id, "asset_ids": [a.id for a in assets]}


@router.post("/assets/{asset_id}/retry", status_code=202)
def retry(asset_id: int, bg: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    a = _asset(db, asset_id)
    if a.status != "Failed":
        raise HTTPException(409, "Only a Failed asset can be retried")
    _require_ready_storyboard(a.scene.storyboard)
    _check_budget(db, 1)
    a.status, a.error = "Pending", ""
    audit(db, user, "asset.retry", "asset", a.id)
    db.commit()
    job = _start_job(db, bg, [a], "asset.image", a.scene.storyboard_id)
    return {"job_id": job.id, "asset_ids": [a.id]}


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: int, db: Session = Depends(get_db), user: User = Depends(PRODUCE)):
    a = _asset(db, asset_id)
    if a.status == "Generating":
        raise HTTPException(409, "Asset is being generated")
    if a.storage_key:
        get_storage().delete(a.storage_key)
    a.status, a.selected, a.storage_key = "Cancelled", False, ""  # row kept: prompt history and cost records stay
    audit(db, user, "asset.delete", "asset", a.id)
    db.commit()
    return {"ok": True}


@router.get("/costs/summary")
def costs_summary(db: Session = Depends(get_db), _: User = Depends(READ)):
    since = _month_start()
    by_provider = db.execute(select(AIUsageCost.provider, func.sum(AIUsageCost.cost), func.count()).where(AIUsageCost.created_at >= since).group_by(AIUsageCost.provider)).all()
    by_topic = db.execute(select(AIUsageCost.topic_id, func.sum(AIUsageCost.cost), func.count()).group_by(AIUsageCost.topic_id)).all()
    titles = {t.id: t.title for t in db.scalars(select(Topic))}
    return {
        "month_spend": month_spend(db), "monthly_budget": get_settings().monthly_budget_usd, "currency": "USD", "estimated": True,
        "by_provider": [{"provider": p, "cost": float(c or 0), "calls": n} for p, c, n in by_provider],
        "by_topic": [{"topic_id": t, "title": titles.get(t, "?"), "cost": float(c or 0), "calls": n} for t, c, n in by_topic],
    }
