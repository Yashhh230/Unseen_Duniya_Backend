"""End-to-end Phase 1 slice: topic -> research -> claim/source mapping -> Hindi script -> approval."""
import os
import tempfile

_db = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_db}"
os.environ["OWNER_EMAIL"] = "owner@test.local"
os.environ["OWNER_PASSWORD"] = "test-password-123"
os.environ["TEXT_PROVIDER"] = "mock"
os.environ["IMAGE_PROVIDER"] = "mock"
os.environ["TTS_PROVIDER"] = "mock"
os.environ["STORAGE_DIR"] = tempfile.mkdtemp()

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"email": "owner@test.local", "password": "test-password-123"})
        assert r.status_code == 200
        client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield client


def test_requires_auth():
    with TestClient(app) as anon:
        assert anon.get("/api/topics").status_code == 401


def test_full_slice(c):
    # discover (background job runs synchronously under TestClient)
    jid = c.post("/api/topics/discover", json={"count": 3}).json()["job_id"]
    assert c.get(f"/api/jobs/{jid}").json()["status"] == "Completed"
    topics = c.get("/api/topics").json()
    assert len(topics) == 3 and topics[0]["total_score"] >= topics[-1]["total_score"]
    tid = topics[0]["id"]

    # script blocked before research
    assert c.post("/api/scripts/generate", json={"topic_id": tid}).status_code == 409
    # research blocked before selection
    assert c.post(f"/api/research/{tid}/start").status_code == 409

    assert c.patch(f"/api/topics/{tid}/status", json={"status": "Selected"}).status_code == 200
    r = c.post(f"/api/research/{tid}/start")
    assert r.status_code == 202
    did = r.json()["dossier_id"]
    d = c.get(f"/api/research/{did}").json()
    assert len(d["claims"]) == 5 and all(x["status"] == "Unverified" for x in d["claims"])

    # still no usable claims -> no script
    assert c.post("/api/scripts/generate", json={"topic_id": tid}).status_code == 409

    # bad source url rejected
    assert c.post(f"/api/research/{did}/sources", json={"title": "x1", "url": "javascript:alert(1)"}).status_code == 422
    d = c.post(f"/api/research/{did}/sources", json={"title": "Source A", "url": "https://example.org/a", "publisher": "Ex"}).json()
    d = c.post(f"/api/research/{did}/sources", json={"title": "Source B", "url": "https://example.org/b"}).json()
    sa, sb = d["sources"][0]["id"], d["sources"][1]["id"]
    c1, c2 = d["claims"][0]["id"], d["claims"][1]["id"]

    # cannot mark Verified without evidence
    assert c.patch(f"/api/research/claims/{c1}", json={"status": "Verified"}).status_code == 409
    # link evidence
    d = c.put(f"/api/research/claims/{c1}/links", json={"links": [{"source_id": sa, "stance": "supports"}]}).json()
    assert next(x for x in d["claims"] if x["id"] == c1)["status"] == "Supported"
    # conflicting evidence is visible
    d = c.put(f"/api/research/claims/{c2}/links", json={"links": [
        {"source_id": sa, "stance": "supports"}, {"source_id": sb, "stance": "contradicts"}]}).json()
    assert next(x for x in d["claims"] if x["id"] == c2)["status"] == "Conflicting"

    # generate script from supported claims only
    jid = c.post("/api/scripts/generate", json={"topic_id": tid}).json()["job_id"]
    assert c.get(f"/api/jobs/{jid}").json()["status"] == "Completed"
    s = c.get(f"/api/scripts/by-topic/{tid}").json()
    assert s["current_version"] == 1 and s["content"]["hook"]
    cited = {cid for sec in s["content"]["sections"] for cid in sec["claim_ids"]}
    assert cited == {c1}  # conflicting/unverified claims never reach the script

    # human edit creates version 2; cite the conflicting claim -> approval blocked
    content = s["content"]
    content["sections"][1]["narration_hi"] = "संपादित कथन"
    content["sections"][1]["claim_ids"] = [c1, c2]
    s2 = c.put(f"/api/scripts/{s['id']}", json={"content": content, "note": "edit"}).json()
    assert s2["current_version"] == 2 and len(s2["versions"]) == 2
    r = c.post(f"/api/scripts/{s['id']}/approve")
    assert r.status_code == 409 and r.json()["detail"]["problems"][0]["claim_id"] == c2

    # unknown claim id rejected on save
    bad = {**content, "sections": [{**content["sections"][0], "claim_ids": [99999]}]}
    assert c.put(f"/api/scripts/{s['id']}", json={"content": bad}).status_code == 422

    # fix: remove conflicting cite, approve
    content["sections"][1]["claim_ids"] = [c1]
    c.put(f"/api/scripts/{s['id']}", json={"content": content, "note": "fixed"})
    r = c.post(f"/api/scripts/{s['id']}/approve")
    assert r.status_code == 200 and r.json()["status"] == "Approved" and r.json()["approved_version"] == 3

    # history retrievable
    old = c.get(f"/api/scripts/{s['id']}", params={"version": 1}).json()
    assert old["viewing_version"] == 1
    assert c.get("/api/dashboard").json()["scripts"]["Approved"] == 1
    assert any(a["action"] == "script.approve" for a in c.get("/api/audit").json())


def test_storyboard(c):
    s = c.get("/api/scripts").json()[0]
    sid, tid = s["id"], s["topic_id"]
    assert s["status"] == "Approved"

    # generate (job runs inline)
    jid = c.post("/api/storyboards/generate", json={"script_id": sid}).json()["job_id"]
    assert c.get(f"/api/jobs/{jid}").json()["status"] == "Completed"
    sb = c.get(f"/api/storyboards/by-script/{sid}").json()
    assert sb["status"] == "Draft" and not sb["stale"] and len(sb["scenes"]) >= 3
    assert [x["position"] for x in sb["scenes"]] == list(range(1, len(sb["scenes"]) + 1))
    assert all(x["narration_hi"] and x["visual_prompt"] and x["duration_sec"] >= 1 for x in sb["scenes"])
    assert c.get(f"/api/topics/{tid}").json()["storyboard_id"] == sb["id"]

    # regenerate needs explicit replace
    assert c.post("/api/storyboards/generate", json={"script_id": sid}).status_code == 409

    # edit scene, validations, approval reset
    first = sb["scenes"][0]
    assert c.put(f"/api/storyboards/scenes/{first['id']}", json={"asset_type": "bogus"}).status_code == 422
    assert c.put(f"/api/storyboards/scenes/{first['id']}", json={"claim_ids": [99999]}).status_code == 422
    sb2 = c.put(f"/api/storyboards/scenes/{first['id']}", json={"visual_prompt": "Edited prompt", "asset_type": "ai_video"}).json()
    assert sb2["scenes"][0]["visual_prompt"] == "Edited prompt" and sb2["scenes"][0]["asset_type"] == "ai_video"

    # add, reorder, delete
    n = len(sb2["scenes"])
    sb3 = c.post(f"/api/storyboards/{sb['id']}/scenes", params={"after_position": 1}).json()
    assert len(sb3["scenes"]) == n + 1 and sb3["scenes"][1]["heading"] == "New scene"
    # approval blocked: new scene is empty
    assert c.post(f"/api/storyboards/{sb['id']}/approve").status_code == 409
    ids = [x["id"] for x in sb3["scenes"]]
    assert c.post(f"/api/storyboards/{sb['id']}/reorder", json={"scene_ids": ids[:-1]}).status_code == 422
    sb4 = c.delete(f"/api/storyboards/scenes/{ids[1]}").json()
    assert len(sb4["scenes"]) == n

    # approve, then edit resets, approve again
    assert c.post(f"/api/storyboards/{sb['id']}/approve").json()["status"] == "Approved"
    c.put(f"/api/storyboards/scenes/{first['id']}", json={"notes": "tweak"})
    assert c.get(f"/api/storyboards/{sb['id']}").json()["status"] == "Draft"
    assert c.post(f"/api/storyboards/{sb['id']}/approve").json()["status"] == "Approved"

    # script edit makes storyboard stale and blocks approval
    cur = c.get(f"/api/scripts/{sid}").json()
    c.put(f"/api/scripts/{sid}", json={"content": cur["content"], "note": "late edit"})
    assert c.get(f"/api/storyboards/{sb['id']}").json()["stale"] is True
    assert c.post(f"/api/storyboards/{sb['id']}/approve").status_code == 409
    # cannot regenerate until script re-approved
    assert c.post("/api/storyboards/generate", json={"script_id": sid, "replace": True}).status_code == 409
    c.post(f"/api/scripts/{sid}/approve")
    jid = c.post("/api/storyboards/generate", json={"script_id": sid, "replace": True}).json()["job_id"]
    assert c.get(f"/api/jobs/{jid}").json()["status"] == "Completed"
    fresh = c.get(f"/api/storyboards/{sb['id']}").json()
    assert not fresh["stale"] and fresh["status"] == "Draft"


def test_images(c, monkeypatch):
    from app.providers import ProviderTransientError
    from app.providers.image import MockImageProvider

    s = c.get("/api/scripts").json()[0]
    sb = c.get(f"/api/storyboards/by-script/{s['id']}").json()
    sbid, scenes = sb["id"], sb["scenes"]

    # blocked until storyboard approved
    assert c.post(f"/api/scenes/{scenes[0]['id']}/generate-assets", json={}).status_code == 409
    assert c.post(f"/api/storyboards/{sbid}/approve").status_code == 200

    # batch: one image per scene, first one auto-selected
    r = c.post(f"/api/storyboards/{sbid}/generate-assets", json={})
    assert r.status_code == 202
    assert c.get(f"/api/jobs/{r.json()['job_id']}").json()["result"]["ready"] == len(scenes)
    data = c.get(f"/api/storyboards/{sbid}/assets").json()
    assert len(data["assets"]) == len(scenes)
    assert all(a["status"] == "Ready" and a["selected"] and a["provenance"]["synthetic"] for a in data["assets"])
    assert "Style:" in data["assets"][0]["full_prompt"]
    f = c.get(f"/api/assets/{data['assets'][0]['id']}/file")
    assert f.status_code == 200 and f.headers["content-type"] == "image/png"
    assert f.headers["x-content-type-options"] == "nosniff" and f.content[:8] == b"\x89PNG\r\n\x1a\n"
    # nothing missing now
    assert c.post(f"/api/storyboards/{sbid}/generate-assets", json={}).status_code == 409
    assert c.get(f"/api/assets/{data['assets'][0]['id']}/file", headers={"Authorization": ""}).status_code == 401

    # extra candidates for one scene, then switch selection
    sid0 = scenes[0]["id"]
    c.post(f"/api/scenes/{sid0}/generate-assets", json={"count": 2, "aspect_ratio": "9:16", "prompt": "Alt prompt"})
    mine = [a for a in c.get(f"/api/storyboards/{sbid}/assets").json()["assets"] if a["scene_id"] == sid0]
    vert = [a for a in mine if a["aspect_ratio"] == "9:16"]
    assert len(vert) == 2 and vert[0]["selected"] and not vert[1]["selected"] and vert[0]["prompt"] == "Alt prompt"
    assert (vert[0]["width"], vert[0]["height"]) == (1080, 1920)
    c.post(f"/api/assets/{vert[1]['id']}/select")
    vert = [a for a in c.get(f"/api/storyboards/{sbid}/assets").json()["assets"] if a["scene_id"] == sid0 and a["aspect_ratio"] == "9:16"]
    assert [a["selected"] for a in vert] == [False, True]
    assert c.post(f"/api/scenes/{sid0}/generate-assets", json={"aspect_ratio": "4:3"}).status_code == 422

    # variation keeps lineage
    c.post(f"/api/assets/{vert[0]['id']}/variation")
    allv = c.get(f"/api/storyboards/{sbid}/assets").json()["assets"]
    assert any(a["parent_asset_id"] == vert[0]["id"] for a in allv)

    # cost attribution + budget guard
    monkeypatch.setattr(MockImageProvider, "cost_usd", 0.5)
    before = c.get("/api/costs/summary").json()["month_spend"]
    c.post(f"/api/scenes/{sid0}/generate-assets", json={})
    after = c.get("/api/costs/summary").json()
    assert round(after["month_spend"] - before, 2) == 0.5 and after["by_topic"][0]["calls"] >= 1
    monkeypatch.setattr(MockImageProvider, "cost_usd", 1000.0)
    r = c.post(f"/api/scenes/{sid0}/generate-assets", json={})
    assert r.status_code == 409 and "budget" in r.json()["detail"]["message"].lower()
    monkeypatch.setattr(MockImageProvider, "cost_usd", 0.0)

    # transient failure is retried and the asset still finishes
    real = MockImageProvider.generate
    calls = {"n": 0}

    def flaky(self, prompt, aspect, seed):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderTransientError("rate limited")
        return real(self, prompt, aspect, seed)

    monkeypatch.setattr(MockImageProvider, "generate", flaky)
    r = c.post(f"/api/scenes/{sid0}/generate-assets", json={}).json()
    job = c.get(f"/api/jobs/{r['job_id']}").json()
    assert job["status"] == "Completed" and job["attempts"] == 2
    assert c.get(f"/api/storyboards/{sbid}/assets").json()["assets"][-1]["status"] == "Ready"

    # permanent failure marks the asset Failed; retry succeeds once provider is healthy
    def broken(self, prompt, aspect, seed):
        raise RuntimeError("content policy")

    monkeypatch.setattr(MockImageProvider, "generate", broken)
    r = c.post(f"/api/scenes/{sid0}/generate-assets", json={}).json()
    a = next(x for x in c.get(f"/api/storyboards/{sbid}/assets").json()["assets"] if x["id"] == r["asset_ids"][0])
    assert a["status"] == "Failed" and "content policy" in a["error"]
    monkeypatch.setattr(MockImageProvider, "generate", real)
    assert c.post(f"/api/assets/{a['id']}/retry").status_code == 202
    a2 = next(x for x in c.get(f"/api/storyboards/{sbid}/assets").json()["assets"] if x["id"] == a["id"])
    assert a2["status"] == "Ready"

    # delete removes file, keeps cost history
    assert c.delete(f"/api/assets/{a['id']}").status_code == 200
    assert c.get(f"/api/assets/{a['id']}/file").status_code == 404
    assert all(x["id"] != a["id"] for x in c.get(f"/api/storyboards/{sbid}/assets").json()["assets"])

    # non-image scene types are rejected
    c.put(f"/api/storyboards/scenes/{scenes[1]['id']}", json={"asset_type": "graphic"})
    c.post(f"/api/storyboards/{sbid}/approve")
    assert c.post(f"/api/scenes/{scenes[1]['id']}/generate-assets", json={}).status_code == 409


def test_video(c):
    s = c.get("/api/scripts").json()[0]
    sb = c.get(f"/api/storyboards/by-script/{s['id']}").json()
    sbid = sb["id"]
    # short scenes keep the real FFmpeg render fast; edits reset approval, so re-approve
    for sc in sb["scenes"]:
        c.put(f"/api/storyboards/scenes/{sc['id']}", json={"duration_sec": 2})
    assert c.post(f"/api/storyboards/{sbid}/approve").status_code == 200

    # nothing spoken yet -> render lists exactly what is missing
    r = c.post("/api/videos/render", json={"storyboard_id": sbid, "quality": "draft"})
    assert r.status_code == 409 and len(r.json()["detail"]["missing"]) == len(sb["scenes"])
    assert "no narration audio" in r.json()["detail"]["missing"][0]["problems"]

    # producer may generate media; viewer may not
    c.post("/api/users", json={"email": "p@test.local", "password": "producer-pass-123", "role": "producer"})
    with TestClient(app) as p:
        tok = p.post("/api/auth/login", json={"email": "p@test.local", "password": "producer-pass-123"}).json()["access_token"]
        p.headers["Authorization"] = f"Bearer {tok}"
        jid = p.post(f"/api/storyboards/{sbid}/voiceover").json()["job_id"]
        assert p.get(f"/api/jobs/{jid}").json()["result"]["ready"] == len(sb["scenes"])
        assert p.post("/api/storyboards/%d/approve" % sbid).status_code == 403  # producers cannot approve
    vos = c.get(f"/api/storyboards/{sbid}/voiceovers").json()
    assert len(vos) == len(sb["scenes"]) and all(v["status"] == "Ready" and v["duration_sec"] == 2 and not v["outdated"] for v in vos)
    wav = c.get(f"/api/voiceovers/{vos[0]['id']}/file")
    assert wav.status_code == 200 and wav.content[:4] == b"RIFF"
    assert c.post(f"/api/storyboards/{sbid}/voiceover").status_code == 409  # all up to date

    # real FFmpeg draft render
    r = c.post("/api/videos/render", json={"storyboard_id": sbid, "quality": "draft"})
    assert r.status_code == 202
    job = c.get(f"/api/jobs/{r.json()['job_id']}").json()
    assert job["status"] == "Completed", job
    v = c.get(f"/api/videos/{r.json()['render_id']}").json()
    assert v["status"] == "Ready" and (v["width"], v["height"]) == (960, 540)
    assert v["qa"]["duration_ok"] and v["qa"]["has_video_h264"] and v["qa"]["has_audio_aac"] and v["qa"]["size_ok"]
    assert abs(v["duration_sec"] - len(sb["scenes"]) * 2.35) < 1.5

    # streaming link: short-lived token, Range supported, token cannot act as a login
    url = c.post(f"/api/videos/{v['id']}/play-url").json()["url"]
    with TestClient(app) as anon:
        full = anon.get(url)
        assert full.status_code == 200 and full.headers["content-type"] == "video/mp4" and b"ftyp" in full.content[:64]
        part = anon.get(url, headers={"Range": "bytes=0-99"})
        assert part.status_code == 206 and len(part.content) == 100
        assert anon.get(f"/api/videos/{v['id']}/stream?t=bad").status_code == 401
        assert anon.get(f"/api/videos/{v['id'] + 1}/stream?t=" + url.split("t=")[1]).status_code in (401, 404)
        tok = url.split("t=")[1]
        assert anon.get("/api/topics", headers={"Authorization": f"Bearer {tok}"}).status_code == 401

    # editing narration makes the audio outdated and blocks rendering until re-voiced
    sc0 = sb["scenes"][0]
    c.put(f"/api/storyboards/scenes/{sc0['id']}", json={"narration_hi": "नई पंक्ति"})
    c.post(f"/api/storyboards/{sbid}/approve")
    assert c.get(f"/api/storyboards/{sbid}/voiceovers").json()[0]["outdated"] is True
    r = c.post("/api/videos/render", json={"storyboard_id": sbid, "quality": "draft"})
    assert r.status_code == 409 and "narration changed" in r.json()["detail"]["missing"][0]["problems"][0]
    assert c.post("/api/videos/render", json={"storyboard_id": sbid, "quality": "ultra"}).status_code == 422


def test_role_enforced(c):
    r = c.post("/api/users", json={"email": "v@test.local", "password": "viewer-pass-123", "role": "viewer"})
    assert r.status_code == 201
    with TestClient(app) as v:
        tok = v.post("/api/auth/login", json={"email": "v@test.local", "password": "viewer-pass-123"}).json()["access_token"]
        v.headers["Authorization"] = f"Bearer {tok}"
        assert v.get("/api/topics").status_code == 200
        assert v.post("/api/topics/discover", json={}).status_code == 403
        assert v.get("/api/audit").status_code == 403


def test_progress_and_job_topic(c):
    t = next(x for x in c.get("/api/topics").json() if x["research"])
    assert t["research"]["claims"] == 5 and t["research"]["sources"] >= 1
    assert t["research"]["verified"] <= t["research"]["supported"] <= t["research"]["claims"]
    assert t["script_status"]
    jobs = c.get("/api/jobs?limit=20").json()
    assert any(j["topic_id"] == t["id"] and j["topic_title"] == t["title"] for j in jobs)
    assert all(j["topic_id"] is None for j in jobs if j["kind"] == "topic.discover")
