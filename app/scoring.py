from .config import get_settings

CRITERIA = tuple(get_settings().score_weights.keys())


def clamp_scores(scores: dict) -> dict:
    out = {}
    for k in CRITERIA:
        try:
            v = float(scores.get(k, 0))
        except (TypeError, ValueError):
            v = 0.0
        out[k] = max(0.0, min(10.0, v))
    return out


def total_score(scores: dict) -> float:
    """Weighted score on a 0-100 scale (criteria are 0-10)."""
    w = get_settings().score_weights
    s = clamp_scores(scores)
    return round(sum(s[k] * w[k] for k in CRITERIA) * 10, 1)
