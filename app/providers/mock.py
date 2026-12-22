"""Offline provider: deterministic placeholder output so the whole workflow runs without an API key.

Output is clearly a PLACEHOLDER. Claims it proposes are research questions, not facts.
"""
from .base import TextGenerationProvider

_SEED = [
    ("Hidden systems", "The undersea cables that carry the internet",
     "Almost all intercontinental data travels through cables on the seabed.",
     {"audience_interest": 8, "storytelling": 7, "originality": 6, "visual_potential": 8, "research_availability": 9, "evergreen": 9}),
    ("Forgotten history", "Derinkuyu: the underground city of Cappadocia",
     "A multi-level underground city able to shelter thousands of people.",
     {"audience_interest": 8, "storytelling": 8, "originality": 7, "visual_potential": 9, "research_availability": 7, "evergreen": 9}),
    ("Engineering & failures", "The Tacoma Narrows Bridge collapse",
     "A bridge failure that changed how engineers think about wind and resonance.",
     {"audience_interest": 7, "storytelling": 8, "originality": 4, "visual_potential": 8, "research_availability": 9, "evergreen": 8}),
    ("Science explained", "Why the deep ocean glows",
     "Bioluminescence is the dominant form of light in the deep sea.",
     {"audience_interest": 7, "storytelling": 7, "originality": 6, "visual_potential": 10, "research_availability": 8, "evergreen": 9}),
    ("Hidden systems", "How a container ship port actually runs",
     "The choreography of cranes, trucks and software behind global trade.",
     {"audience_interest": 7, "storytelling": 6, "originality": 7, "visual_potential": 8, "research_availability": 8, "evergreen": 8}),
    ("Forgotten history", "The stepwells of Gujarat and Rajasthan",
     "Monumental water architecture built to survive dry seasons.",
     {"audience_interest": 8, "storytelling": 7, "originality": 7, "visual_potential": 9, "research_availability": 7, "evergreen": 9}),
    ("Future worlds", "Space-based solar power",
     "Collecting sunlight in orbit and beaming energy to Earth.",
     {"audience_interest": 6, "storytelling": 6, "originality": 7, "visual_potential": 7, "research_availability": 6, "evergreen": 6}),
    ("Engineering & failures", "The Panama Canal and the lock system",
     "How ships are lifted over a continent using water alone.",
     {"audience_interest": 7, "storytelling": 7, "originality": 5, "visual_potential": 8, "research_availability": 9, "evergreen": 9}),
    ("Science explained", "How the Moon stabilises Earth's tilt",
     "The Moon's gravity is linked to long-term climate stability.",
     {"audience_interest": 6, "storytelling": 6, "originality": 6, "visual_potential": 7, "research_availability": 8, "evergreen": 9}),
    ("Hidden systems", "The invisible grid: how electricity stays balanced",
     "Supply and demand must match every second across a continent.",
     {"audience_interest": 6, "storytelling": 6, "originality": 7, "visual_potential": 6, "research_availability": 8, "evergreen": 8}),
]


class MockProvider(TextGenerationProvider):
    name = "mock"

    def suggest_topics(self, pillar, count, existing_titles):
        have = {t.lower() for t in existing_titles}
        out = []
        for p, title, summary, scores in _SEED:
            if title.lower() in have or (pillar and p != pillar):
                continue
            out.append({
                "title": title, "pillar": p, "summary": summary,
                "rationale": "Placeholder suggestion from the offline mock provider. Verify originality and sources before selecting.",
                "scores": scores,
            })
            if len(out) >= count:
                break
        return out

    def propose_claims(self, topic):
        t = topic["title"]
        return [
            {"text": f"[Verify] Origin: when and why {t} came to exist, with exact dates and people.", "claim_type": "Fact"},
            {"text": f"[Verify] Scale: key measurable figures (size, cost, quantity) for {t}.", "claim_type": "Estimate"},
            {"text": f"[Verify] Mechanism: how {t} works in practice, step by step.", "claim_type": "Fact"},
            {"text": f"[Verify] Turning point: the most significant event or discovery connected to {t}.", "claim_type": "Fact"},
            {"text": f"[Verify] Why it matters today for ordinary people.", "claim_type": "Interpretation"},
        ]

    def generate_storyboard(self, topic, script):
        from ..scriptutil import est_seconds

        cams = ["Slow push-in", "Slow pan left to right", "Static wide shot", "Gentle tilt up", "Slow pull-back"]
        lights = ["Soft natural daylight", "Low-key dramatic", "Warm golden hour", "Cool blue ambient", "Torch-lit, high contrast"]
        scenes = []

        def add(heading, narration, visual, claims):
            i = len(scenes)
            scenes.append({
                "heading": heading, "narration_hi": narration,
                "visual_prompt": f"[MOCK] {visual or topic['title']}, cinematic documentary style, 16:9",
                "camera_movement": cams[i % len(cams)], "lighting": lights[i % len(lights)],
                "asset_type": "ai_image", "claim_ids": claims, "realistic_depiction": False,
            })

        def chunks(text):
            parts = [p.strip() for p in text.replace("।", "।\n").replace(". ", ".\n").splitlines() if p.strip()]
            cur = ""
            for p in parts:
                cur = f"{cur} {p}".strip()
                if est_seconds(cur) >= 8:
                    yield cur
                    cur = ""
            if cur:
                yield cur

        if script.get("hook"):
            add("Hook", script["hook"], "Striking opening image", [])
        for sec in script["sections"]:
            for n, part in enumerate(chunks(sec["narration_hi"]), start=1):
                add(f"{sec['heading']} ({n})", part, sec.get("visual_cue", ""), list(sec.get("claim_ids", [])))
        return scenes

    def generate_script(self, topic, claims, target_seconds=None):
        sections = [{
            "heading": "शुरुआत",
            "narration_hi": f"[MOCK] आज हम बात करेंगे {topic['title']} की — एक ऐसी कहानी जो दुनिया के पर्दे के पीछे चलती है।",
            "visual_cue": "Wide establishing shot, slow push-in",
            "audio_cue": "Low ambient pad",
            "claim_ids": [],
        }]
        for i, c in enumerate(claims[:6], start=1):
            sections.append({
                "heading": f"भाग {i}",
                "narration_hi": f"[MOCK] अब एक अहम पहलू: {c['text']}",
                "visual_cue": "Scene illustrating this claim; use licensed or original media",
                "audio_cue": "Gentle rhythmic build",
                "claim_ids": [c["id"]],
            })
        sections.append({
            "heading": "निष्कर्ष",
            "narration_hi": "[MOCK] तो यही थी इस कहानी की झलक। आपको क्या सबसे ज़्यादा हैरान करने वाला लगा? कमेंट में बताइए।",
            "visual_cue": "Pull-back shot, end card",
            "audio_cue": "Resolve and fade",
            "claim_ids": [],
        })
        return {
            "title": topic["title"],
            "hook": f"[MOCK] क्या आप जानते हैं कि {topic['title']} के पीछे एक ऐसी कहानी छिपी है जिसे बहुत कम लोग जानते हैं?",
            "sections": sections,
        }
