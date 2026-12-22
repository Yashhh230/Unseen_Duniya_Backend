from fastapi import HTTPException

WORDS_PER_SECOND = 2.2  # rough Hindi narration pace; tune per voice later


def est_seconds(text: str) -> int:
    return max(1, round(len((text or "").split()) / WORDS_PER_SECOND))


def normalize_content(content: dict, allowed_claim_ids: set[int] | None = None) -> dict:
    """Validate shape, compute estimated durations, and keep claim references honest."""
    if not isinstance(content, dict) or not isinstance(content.get("sections"), list) or not content["sections"]:
        raise HTTPException(422, "Script needs at least one section")
    sections = []
    for i, s in enumerate(content["sections"], start=1):
        narration = str(s.get("narration_hi", "")).strip()
        ids = [int(x) for x in s.get("claim_ids", []) or []]
        if allowed_claim_ids is not None:
            bad = [x for x in ids if x not in allowed_claim_ids]
            if bad:
                raise HTTPException(422, f"Section {i} references unknown claim ids {bad}")
        sections.append({
            "heading": str(s.get("heading", f"Section {i}")).strip(),
            "narration_hi": narration,
            "visual_cue": str(s.get("visual_cue", "")).strip(),
            "audio_cue": str(s.get("audio_cue", "")).strip(),
            "est_seconds": est_seconds(narration),
            "claim_ids": ids,
        })
    hook = str(content.get("hook", "")).strip()
    return {
        "hook": hook,
        "hook_est_seconds": est_seconds(hook) if hook else 0,
        "sections": sections,
        "total_est_seconds": sum(x["est_seconds"] for x in sections) + (est_seconds(hook) if hook else 0),
    }
