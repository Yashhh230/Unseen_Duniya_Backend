from abc import ABC, abstractmethod


class ProviderTransientError(Exception):
    """Retryable provider failure (rate limit, timeout, 5xx)."""


class TextGenerationProvider(ABC):
    """ITextGenerationProvider (SRS 8.2). Business logic depends only on this interface."""

    name: str = "base"

    @abstractmethod
    def suggest_topics(self, pillar: str | None, count: int, existing_titles: list[str]) -> list[dict]:
        """Return [{title, pillar, summary, rationale, scores{criterion: 0-10}}]."""

    @abstractmethod
    def propose_claims(self, topic: dict) -> list[dict]:
        """Return candidate claims to research: [{text, claim_type}]. Must NOT invent citations."""

    @abstractmethod
    def generate_script(self, topic: dict, claims: list[dict], target_seconds: int | None = None) -> dict:
        """Return {title, hook, sections:[{heading, narration_hi, visual_cue, audio_cue, claim_ids}]}
        using ONLY the supplied claims as facts."""

    @abstractmethod
    def generate_storyboard(self, topic: dict, script: dict) -> list[dict]:
        """Split an approved script ({hook, sections}) into scenes:
        [{heading, narration_hi, visual_prompt, camera_movement, lighting, asset_type, claim_ids, realistic_depiction}].
        Narration across scenes must reproduce the script text; claim_ids only from the section's own claim_ids."""
