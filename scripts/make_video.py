"""Run script -> storyboard -> images -> narration -> render for one topic whose claims already have sources.
Usage: python scripts/make_video.py <topic_id> [draft|full] [target_seconds] [aspect 16:9|9:16]   Output: ../sample_output/topic_<id>_<quality>.mp4 (+ 1.25x copy)"""
import subprocess
import sys

sys.path.insert(0, ".")
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.render import ffmpeg_exe
from app.storage import get_storage
from app.db import SessionLocal
from app.models import VideoRender

topic_id = int(sys.argv[1])
quality = sys.argv[2] if len(sys.argv) > 2 else "full"
target = int(sys.argv[3]) if len(sys.argv) > 3 else None
aspect = sys.argv[4] if len(sys.argv) > 4 else "16:9"
S = get_settings()


def log(m):
    print(m, flush=True)


with TestClient(app) as c:
    tok = c.post("/api/auth/login", json={"email": S.owner_email, "password": S.owner_password}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {tok}"

    def ok(r, what):
        assert r.status_code in (200, 201, 202), (what, r.status_code, r.text[:400])
        if "job_id" in r.json():
            j = c.get(f"/api/jobs/{r.json()['job_id']}").json()
            assert j["status"] == "Completed", (what, j["status"], j["error"])
        return r.json()

    sc = c.get(f"/api/scripts/by-topic/{topic_id}")
    cur = sc.json() if sc.status_code == 200 else None
    est = cur["content"]["total_est_seconds"] if cur and cur.get("content") else None
    fits = est is not None and (target is None or abs(est - target) <= target * 0.15)
    replaced = False
    if not fits:
        log(f"script (target {target}s)...")
        ok(c.post("/api/scripts/generate", json={"topic_id": topic_id, "target_seconds": target}), "script")
        sc = c.get(f"/api/scripts/by-topic/{topic_id}")
        replaced = True
    sc = sc.json()
    if sc["status"] != "Approved":
        ok(c.post(f"/api/scripts/{sc['id']}/approve"), "approve script")
    log(f"script approved: ~{sc['content']['total_est_seconds']}s")

    sb = c.get(f"/api/storyboards/by-script/{sc['id']}")
    if replaced or sb.status_code != 200 or not sb.json() or sb.json().get("stale"):
        log("storyboard...")
        ok(c.post("/api/storyboards/generate", json={"script_id": sc["id"], "replace": True}), "storyboard")
        sb = c.get(f"/api/storyboards/by-script/{sc['id']}")
    sb = sb.json()
    for s in sb["scenes"]:  # no footage import yet: every scene becomes an AI image
        if s["asset_type"] != "ai_image":
            c.put(f"/api/storyboards/scenes/{s['id']}", json={"asset_type": "ai_image"})
    sb = c.get(f"/api/storyboards/{sb['id']}").json()
    if sb["status"] != "Approved":
        ok(c.post(f"/api/storyboards/{sb['id']}/approve"), "approve storyboard")
    log(f"storyboard approved: {len(sb['scenes'])} scenes")

    if S.render_style != "cartoon":
        r = c.post(f"/api/storyboards/{sb['id']}/generate-assets", json={"aspect_ratio": aspect})
        if r.status_code != 409:
            ok(r, "images")
        log("images ready")
    r = c.post(f"/api/storyboards/{sb['id']}/voiceover")
    if r.status_code != 409:
        res = ok(r, "voiceover")
        log(f"narration: {c.get(f'/api/jobs/{r.json()['job_id']}').json()['result']}")
    r = c.post("/api/videos/render", json={"storyboard_id": sb["id"], "quality": quality, "aspect_ratio": aspect})
    assert r.status_code == 202, r.text
    ok(r, "render")
    v = c.get(f"/api/videos/{r.json()['render_id']}").json()
    log(f"render: {v['width']}x{v['height']} {v['duration_sec']:.1f}s {v['size_bytes']/1e6:.1f}MB qa={v['qa']}")
    with SessionLocal() as db:
        data = get_storage().get(db.get(VideoRender, v["id"]).storage_key)
    out = f"../sample_output/topic_{topic_id}_{S.render_style}_{aspect.replace(':', 'x')}_{quality}.mp4"
    open(out, "wb").write(data)
    fast = out.replace(".mp4", "_1.25x.mp4")
    subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", out, "-filter_complex", "[0:v]setpts=PTS/1.25[v];[0:a]atempo=1.25[a]",
                    "-map", "[v]", "-map", "[a]", "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", fast], check=True)
    log(f"DONE {out} and {fast}")
