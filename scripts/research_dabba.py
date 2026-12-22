"""One-off: attach a real source to topic 11 claims, reword claims to what the source says, link evidence."""
import sys
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
from app.main import app
from app.config import get_settings

S = get_settings()
URL = "https://en.wikipedia.org/wiki/Dabbawala"
with TestClient(app) as c:
    tok = c.post("/api/auth/login", json={"email": S.owner_email, "password": S.owner_password}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {tok}"
    d = c.get("/api/research/by-topic/11").json()
    did = d["id"]
    if not any(s["url"] == URL for s in d["sources"]):
        r = c.post(f"/api/research/{did}/sources", json={
            "title": "Dabbawala", "url": URL, "publisher": "Wikipedia (tertiary source; upgrade to primary/news sources before publishing)",
            "excerpt": "Founded 1890 by Mahadeo Havaji Bachche; 175,000-200,000 lunch boxes/day by 4,500-5,000 dabbawalas; boxes marked with colour and number codes; "
                       "loaded on trains; most are Varkari sect; one-in-six-million figure is only an informal 1998 estimate, not a rigorous study; invited to Charles & Camilla wedding 2005.",
        })
        assert r.status_code == 201, r.text
    d = c.get("/api/research/by-topic/11").json()
    sid = next(s["id"] for s in d["sources"] if s["url"] == URL)
    plan = {  # claim id -> (new text or None, stance, note)
        6: (None, "supports", "Wikipedia: Mahadeo Havaji Bachche started the service in 1890"),
        7: ("Between 175,000 and 200,000 lunch boxes are moved each day by roughly 4,500 to 5,000 dabbawalas.", "supports", "Reworded to the source's range"),
        8: ("Dabbawalas are often said to make fewer than one mistake in six million deliveries, but this figure is only an informal 1998 estimate, not a rigorous study.", "supports", "Source states the figure is an estimate, not rigorous"),
        9: ("Dabbawalas mark each lunch box with a colour and number code that identifies the starting station, the destination and the recipient.", "supports", "Colour-coding section"),
        11: (None, "supports", "Tiffins are loaded onto the morning train and sorted in the luggage compartment"),
        12: ("Most dabbawalas are related to each other and belong to the Varkari sect of Maharashtra.", "supports", "Ethnicity section"),
        14: ("Dabbawalas were invited to the wedding of Prince Charles and Camilla Parker Bowles in 2005.", "supports", "Notable events section"),
    }
    for cid, (txt, stance, note) in plan.items():
        if txt:
            assert c.patch(f"/api/research/claims/{cid}", json={"text": txt, "claim_type": "Fact" if cid != 7 else "Estimate"}).status_code == 200
        r = c.put(f"/api/research/claims/{cid}/links", json={"links": [{"source_id": sid, "stance": stance, "note": note}]})
        assert r.status_code == 200, r.text
    d = c.get("/api/research/by-topic/11").json()
    for cl in d["claims"]:
        print(cl["id"], cl["status"], cl["text"][:70])
