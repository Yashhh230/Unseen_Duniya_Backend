import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from .config import get_settings
from .db import Base, SessionLocal, engine
from .models import Channel, User
from .routers import assets, auth, ops, research, scripts, storyboards, topics, video
from .security import hash_password


@asynccontextmanager
async def lifespan(_: FastAPI):
    s = get_settings()
    # On a public host, never start with the default password or a throwaway signing key.
    if os.getenv("RAILWAY_ENVIRONMENT_NAME") and (s.owner_password == "change-me-now" or not os.getenv("JWT_SECRET")):
        raise RuntimeError("Set OWNER_PASSWORD and JWT_SECRET in the Railway variables")
    Base.metadata.create_all(engine)  # swap for Alembic migrations before production
    with SessionLocal() as db:
        if not db.scalar(select(User).where(User.role == "owner")):
            db.add(User(email=s.owner_email.lower(), name="Owner", role="owner", password_hash=hash_password(s.owner_password)))
        if not db.scalar(select(Channel)):
            db.add(Channel(name="DUNIYA UNSEEN", tagline="Beyond What You Know", language="hi", timezone="Asia/Kolkata"))
        db.commit()
    yield


app = FastAPI(title="DUNIYA UNSEEN Studio API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)
for r in (auth.router, topics.router, research.router, scripts.router, storyboards.router, assets.router, video.router, ops.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True, "text_provider": get_settings().text_provider}
