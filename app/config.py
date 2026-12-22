import secrets
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://duniya:duniya@localhost:5432/duniya"

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3(cls, v: str) -> str:
        """Hosts such as Railway give postgres:// or postgresql://, which SQLAlchemy maps to psycopg2."""
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    # Random per-process unless JWT_SECRET is set; tokens then reset on restart (safe default).
    jwt_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    jwt_minutes: int = 480
    owner_email: str = "owner@duniyaunseen.local"
    owner_password: str = "change-me-now"
    cors_origins: str = "http://localhost:5173"

    text_provider: str = "mock"  # mock | anthropic | gemini | openai (any OpenAI-compatible server)
    openai_text_model: str = "gpt-4o-mini"  # set to a model your server offers
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"  # listed as free-tier on Google's pricing page; confirm in AI Studio
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"

    image_provider: str = "mock"  # mock | gemini | openai
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    image_model: str = "gpt-image-1"
    gemini_image_model: str = "gemini-3.1-flash-lite-image"  # Nano Banana 2 Lite: cheapest Gemini image model (paid tier)
    gemini_image_size: str = "1K"
    image_cost_usd: float = 0.04  # estimated per-image cost for real providers; check your provider's pricing
    monthly_budget_usd: float = 50.0
    storage_dir: str = "./storage"

    tts_provider: str = "mock"  # mock | gemini
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    gemini_voice: str = "Kore"  # a prebuilt Gemini voice name
    tts_cost_usd_per_scene: float = 0.0  # free tier; set if you move to a paid plan

    render_style: str = "stills"  # stills (images + zoom) | cartoon (free animated host, no images needed)
    presenter_overlay: bool = True  # show the channel presenter photo as a round badge in the corner
    presenter_image: str = ""  # empty: ../frontend/public/presenter.jpg
    ffmpeg_path: str = ""  # empty: use the bundled imageio-ffmpeg binary
    caption_font_file: str = "C:/Windows/Fonts/Nirmala.ttf"  # needs Devanagari glyphs (Linux: Noto Sans Devanagari)
    caption_font_name: str = "Nirmala UI"

    # SRS 2.3 topic scoring weights (configurable via env as JSON if needed)
    score_weights: dict[str, float] = {
        "audience_interest": 0.25,
        "storytelling": 0.20,
        "originality": 0.20,
        "visual_potential": 0.15,
        "research_availability": 0.10,
        "evergreen": 0.10,
    }


def gemini_key(s: "Settings") -> str:
    """GEMINI_API_KEY, or OPENAI_API_KEY when OPENAI_BASE_URL points at Google's OpenAI-compatible endpoint."""
    if s.gemini_api_key:
        return s.gemini_api_key
    return s.openai_api_key if "generativelanguage.googleapis.com" in s.openai_base_url else ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
