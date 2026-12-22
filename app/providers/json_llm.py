"""Shared prompts for any chat-style LLM. Subclasses only implement `_ask(user, max_tokens) -> parsed JSON`."""
import json
import re

from .base import ProviderTransientError, TextGenerationProvider

PILLARS = "Hidden systems, Forgotten history, Science explained, Engineering & failures, Future worlds"
CRITERIA = "audience_interest, storytelling, originality, visual_potential, research_availability, evergreen"

SYSTEM = (
    "You are the editorial research assistant for DUNIYA UNSEEN, a Hindi documentary channel about hidden "
    "systems, forgotten history, science and engineering. Never fabricate citations, quotes, statistics or "
    "expert statements. Reply with valid JSON only, no prose and no code fences."
)


def parse_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    return json.loads(text)


def as_object_list(data) -> list[dict]:
    """Models sometimes wrap the array in an object or add stray strings. Unwrap, or ask the job to retry."""
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), None)
    items = [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    if not items:
        raise ProviderTransientError("Model returned JSON in an unexpected shape; retrying")
    return items


class JsonLLMProvider(TextGenerationProvider):
    def _ask(self, user: str, max_tokens: int = 4096):
        raise NotImplementedError

    def suggest_topics(self, pillar, count, existing_titles):
        return as_object_list(self._ask(
            f"Suggest {count} distinct documentary topics"
            + (f" in the pillar '{pillar}'" if pillar else f" across the pillars: {PILLARS}")
            + f". Avoid these existing titles: {existing_titles}.\n"
            f"Return a JSON array of objects with keys title, pillar, summary, rationale, scores. "
            f"scores has integer 0-10 for: {CRITERIA}. Be honest and conservative with scores."
        ))

    def propose_claims(self, topic):
        return as_object_list(self._ask(
            f"Topic: {topic['title']}\nSummary: {topic.get('summary','')}\n"
            "List 8-12 specific, checkable claims a documentary on this topic would likely make. Each is a "
            "claim a researcher must verify against sources; do NOT cite sources or assert they are verified.\n"
            'Return a JSON array of {"text": str, "claim_type": "Fact"|"Estimate"|"Interpretation"|"Developing"}.'
        ))

    def generate_storyboard(self, topic, script):
        return self._ask(
            f"Topic: {topic['title']}\nApproved Hindi script (JSON): {json.dumps(script, ensure_ascii=False)}\n"
            "Split it into scenes of roughly 5-12 seconds each. Keep every scene's narration_hi copied verbatim from "
            "the script (split only at sentence boundaries, do not rewrite or add facts). For each scene write an "
            "English visual_prompt that is concrete and safe for an image/video model (no real-person likeness, no "
            "fabricated archival footage), a camera_movement, lighting, and asset_type, one of: ai_image, ai_video, "
            "stock_footage, archive, graphic. Set realistic_depiction=true when the scene shows a realistic "
            "depiction of a real place, event or person. Copy claim_ids from the source section only.\n"
            'Return a JSON array of {"heading": str, "narration_hi": str, "visual_prompt": str, '
            '"camera_movement": str, "lighting": str, "asset_type": str, "claim_ids": [int], '
            '"realistic_depiction": bool}.',
            max_tokens=12000,
        )

    def generate_script(self, topic, claims, target_seconds=None):
        listing = json.dumps([{"id": c["id"], "text": c["text"], "type": c["claim_type"]} for c in claims], ensure_ascii=False)
        return self._ask(
            (f"Write a Hindi (Devanagari) documentary script of about {target_seconds} seconds when spoken "
             f"(roughly {int(target_seconds * 2.2)} words in total, never more than {int(target_seconds * 2.6)}), for: {topic['title']}.\n"
             "Pick only the strongest claims; it is fine to leave some out.\n"
             if target_seconds else f"Write a 8-12 minute Hindi (Devanagari) documentary script for: {topic['title']}.\n")
            +
            f"Use ONLY these researched claims as facts: {listing}\n"
            "Rules: strong hook; clear narrative progression; label estimates and interpretations as such in the "
            "narration; do not add facts, numbers, quotes or names that are not in the claims; every section "
            "lists the claim ids it relies on.\n"
            'Return JSON: {"title": str, "hook": str, "sections": [{"heading": str, "narration_hi": str, '
            '"visual_cue": str, "audio_cue": str, "claim_ids": [int]}]}',
            max_tokens=8000,
        )
