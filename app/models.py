"""Phase 1 data model (SRS section 9): identity, channel, discovery/research, editorial, ops.

Script sections live inside ScriptVersion.content (JSON) so every edit is an immutable version.
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


ROLES = ("owner", "editor", "producer", "viewer")
TOPIC_STATUSES = ("Discovered", "Shortlisted", "Selected", "Researching", "ResearchCompleted", "Rejected", "Archived")
CLAIM_TYPES = ("Fact", "Estimate", "Interpretation", "Developing")
CLAIM_STATUSES = ("Unverified", "Supported", "Verified", "Conflicting", "Unsupported")
PILLARS = ("Hidden systems", "Forgotten history", "Science explained", "Engineering & failures", "Future worlds")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Channel(Base):
    __tablename__ = "channels"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    tagline: Mapped[str] = mapped_column(String(200), default="")
    language: Mapped[str] = mapped_column(String(10), default="hi")
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    settings: Mapped[dict] = mapped_column(JSON, default=dict)  # brand, default formats, etc.


class Topic(Base):
    __tablename__ = "topics"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), index=True)
    pillar: Mapped[str] = mapped_column(String(60), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    rationale: Mapped[str] = mapped_column(Text, default="")
    scores: Mapped[dict] = mapped_column(JSON, default=dict)  # criterion -> 0..10
    total_score: Mapped[float] = mapped_column(Float, default=0.0)  # 0..100
    status: Mapped[str] = mapped_column(String(30), default="Discovered", index=True)
    discovery_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    dossier: Mapped["ResearchDossier | None"] = relationship(back_populates="topic", uselist=False)
    script: Mapped["Script | None"] = relationship(back_populates="topic", uselist=False)


class ResearchDossier(Base):
    __tablename__ = "research_dossiers"
    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id"), unique=True)
    status: Mapped[str] = mapped_column(String(30), default="InProgress")  # InProgress | Completed
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    topic: Mapped[Topic] = relationship(back_populates="dossier")
    sources: Mapped[list["Source"]] = relationship(back_populates="dossier", cascade="all, delete-orphan")
    claims: Mapped[list["ResearchClaim"]] = relationship(back_populates="dossier", cascade="all, delete-orphan")


class Source(Base):
    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    dossier_id: Mapped[int] = mapped_column(ForeignKey("research_dossiers.id"), index=True)
    title: Mapped[str] = mapped_column(String(400))
    url: Mapped[str] = mapped_column(String(1000))
    publisher: Mapped[str] = mapped_column(String(200), default="")
    published_at: Mapped[str] = mapped_column(String(30), default="")
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    excerpt: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")

    dossier: Mapped[ResearchDossier] = relationship(back_populates="sources")


class ResearchClaim(Base):
    __tablename__ = "research_claims"
    id: Mapped[int] = mapped_column(primary_key=True)
    dossier_id: Mapped[int] = mapped_column(ForeignKey("research_dossiers.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    claim_type: Mapped[str] = mapped_column(String(20), default="Fact")
    status: Mapped[str] = mapped_column(String(20), default="Unverified")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    origin: Mapped[str] = mapped_column(String(20), default="human")  # human | ai
    notes: Mapped[str] = mapped_column(Text, default="")

    dossier: Mapped[ResearchDossier] = relationship(back_populates="claims")
    links: Mapped[list["ClaimSource"]] = relationship(back_populates="claim", cascade="all, delete-orphan")


class ClaimSource(Base):
    __tablename__ = "claim_sources"
    __table_args__ = (UniqueConstraint("claim_id", "source_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("research_claims.id"), index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    stance: Mapped[str] = mapped_column(String(12), default="supports")  # supports | contradicts
    note: Mapped[str] = mapped_column(Text, default="")

    claim: Mapped[ResearchClaim] = relationship(back_populates="links")


class Script(Base):
    __tablename__ = "scripts"
    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id"), unique=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(30), default="Draft")  # Draft | WaitingForApproval | Approved
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    approved_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    topic: Mapped[Topic] = relationship(back_populates="script")
    versions: Mapped[list["ScriptVersion"]] = relationship(
        back_populates="script", cascade="all, delete-orphan", order_by="ScriptVersion.version_no"
    )
    storyboard: Mapped["Storyboard | None"] = relationship(back_populates="script", uselist=False)


class ScriptVersion(Base):
    __tablename__ = "script_versions"
    __table_args__ = (UniqueConstraint("script_id", "version_no"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("scripts.id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    # {hook: str, sections: [{heading, narration_hi, visual_cue, audio_cue, est_seconds, claim_ids: [int]}]}
    content: Mapped[dict] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(10), default="human")  # ai | human
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    script: Mapped[Script] = relationship(back_populates="versions")


ASSET_TYPES = ("ai_image", "ai_video", "stock_footage", "archive", "graphic")


class Storyboard(Base):
    """Scene-level plan built from one approved script version (SRS FR-06)."""
    __tablename__ = "storyboards"
    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("scripts.id"), unique=True)
    script_version: Mapped[int] = mapped_column(Integer)  # approved script version this was built from
    status: Mapped[str] = mapped_column(String(30), default="Draft")  # Draft | Approved
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    # Prepended to every image prompt for visual consistency across scenes.
    style_guide: Mapped[str] = mapped_column(
        Text, default="Cinematic documentary look, consistent muted colour grade, natural lighting, no text or logos, no real-person likeness"
    )

    script: Mapped[Script] = relationship(back_populates="storyboard")
    scenes: Mapped[list["Scene"]] = relationship(
        back_populates="storyboard", cascade="all, delete-orphan", order_by="Scene.position"
    )


class Scene(Base):
    __tablename__ = "scenes"
    id: Mapped[int] = mapped_column(primary_key=True)
    storyboard_id: Mapped[int] = mapped_column(ForeignKey("storyboards.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(300), default="")
    narration_hi: Mapped[str] = mapped_column(Text, default="")
    duration_sec: Mapped[int] = mapped_column(Integer, default=5)
    visual_prompt: Mapped[str] = mapped_column(Text, default="")
    camera_movement: Mapped[str] = mapped_column(String(120), default="")
    lighting: Mapped[str] = mapped_column(String(120), default="")
    asset_type: Mapped[str] = mapped_column(String(20), default="ai_image")
    claim_ids: Mapped[list] = mapped_column(JSON, default=list)
    realistic_depiction: Mapped[bool] = mapped_column(Boolean, default=False)  # flag for synthetic-media disclosure review
    notes: Mapped[str] = mapped_column(Text, default="")

    storyboard: Mapped[Storyboard] = relationship(back_populates="scenes")
    assets: Mapped[list["Asset"]] = relationship(back_populates="scene", cascade="all, delete-orphan", order_by="Asset.id")
    voiceover: Mapped["Voiceover | None"] = relationship(back_populates="scene", uselist=False, cascade="all, delete-orphan")


ASSET_STATUSES = ("Pending", "Generating", "Ready", "Failed", "Cancelled")
ASPECT_RATIOS = ("16:9", "9:16", "1:1")


class Asset(Base):
    """A generated image for a scene. Every generation is a row, so prompt history is kept."""
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    scene_id: Mapped[int] = mapped_column(ForeignKey("scenes.id"), index=True)
    parent_asset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # set for variations
    kind: Mapped[str] = mapped_column(String(20), default="image")
    status: Mapped[str] = mapped_column(String(20), default="Pending", index=True)
    prompt: Mapped[str] = mapped_column(Text, default="")  # what the user/scene asked for
    full_prompt: Mapped[str] = mapped_column(Text, default="")  # prompt + storyboard style guide, as sent
    aspect_ratio: Mapped[str] = mapped_column(String(8), default="16:9")
    provider: Mapped[str] = mapped_column(String(30), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(60), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    provider_request_id: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)  # synthetic flag, generator, disclosure review
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    scene: Mapped[Scene] = relationship(back_populates="assets")


class Voiceover(Base):
    """Narration audio for one scene (latest take; regenerating overwrites the file)."""
    __tablename__ = "voiceovers"
    id: Mapped[int] = mapped_column(primary_key=True)
    scene_id: Mapped[int] = mapped_column(ForeignKey("scenes.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="Pending")  # Pending|Generating|Ready|Failed
    text: Mapped[str] = mapped_column(Text, default="")  # exact text that was spoken
    provider: Mapped[str] = mapped_column(String(30), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    voice: Mapped[str] = mapped_column(String(60), default="")
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(60), default="")
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    scene: Mapped[Scene] = relationship(back_populates="voiceover")


class VideoRender(Base):
    __tablename__ = "video_renders"
    id: Mapped[int] = mapped_column(primary_key=True)
    storyboard_id: Mapped[int] = mapped_column(ForeignKey("storyboards.id"), index=True)
    aspect_ratio: Mapped[str] = mapped_column(String(8), default="16:9")
    quality: Mapped[str] = mapped_column(String(10), default="full")  # draft | full
    status: Mapped[str] = mapped_column(String(20), default="Queued")  # Queued|Rendering|Ready|Failed
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    fps: Mapped[int] = mapped_column(Integer, default=30)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    script_version: Mapped[int] = mapped_column(Integer, default=0)
    qa: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class AIUsageCost(Base):
    """Per-call cost attribution (SRS FR-20). Kept even if the asset is later deleted."""
    __tablename__ = "ai_usage_costs"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    topic_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(60), default="")
    kind: Mapped[str] = mapped_column(String(20), default="image")
    units: Mapped[float] = mapped_column(Float, default=1.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    estimated: Mapped[bool] = mapped_column(Boolean, default=True)  # true: from configured rate, not a provider invoice
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class WorkflowJob(Base):
    __tablename__ = "workflow_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(20), default="Queued", index=True)  # Queued|Running|Completed|Failed
    progress: Mapped[int] = mapped_column(Integer, default=0)
    ref_type: Mapped[str] = mapped_column(String(30), default="")
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
