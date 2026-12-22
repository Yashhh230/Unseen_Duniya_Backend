"""Free, offline cartoon visuals: an illustrated backdrop plus a flat-art host whose mouth follows the narration audio.
No AI image service involved. Frames are drawn with Pillow and piped to FFmpeg."""
import array
import io
import math
import random
import subprocess
import wave

from PIL import Image, ImageDraw, ImageFilter

# sky top, sky bottom, sun, far buildings, near buildings, ground
PALETTES = [
    ((255, 160, 90), (255, 214, 150), (255, 244, 205), (214, 112, 98), (128, 62, 86), (66, 38, 60)),
    ((36, 56, 128), (126, 112, 196), (255, 226, 176), (62, 62, 124), (34, 34, 82), (20, 20, 52)),
    ((70, 170, 204), (192, 236, 242), (255, 255, 255), (74, 132, 164), (42, 92, 124), (30, 62, 84)),
    ((250, 118, 118), (255, 192, 152), (255, 236, 194), (170, 82, 102), (102, 42, 72), (56, 26, 46)),
    ((92, 62, 152), (232, 132, 162), (255, 212, 152), (122, 62, 132), (72, 32, 92), (42, 20, 62)),
]
SKIN, SKIN_SHADE = (224, 162, 116), (196, 134, 94)
KURTA, KURTA_SHADE = (246, 246, 240), (214, 214, 208)
PROPS = [  # keyword -> prop name
    (("train", "rail", "station", "platform"), "train"),
    (("tiffin", "lunch", "box", "dabba", "container"), "tiffin"),
    (("code", "number", "colour", "color", "mark", "label", "sort"), "tiles"),
    (("bicycle", "cycle", "bike", "deliver", "street"), "bike"),
]


def _grad(w: int, h: int, top, bottom) -> Image.Image:
    col = Image.new("RGB", (1, h))
    px = col.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
    return col.resize((w, h))


def pick_prop(prompt: str) -> str:
    p = prompt.lower()
    for words, name in PROPS:
        if any(w in p for w in words):
            return name
    return "none"


def _prop(d: ImageDraw.ImageDraw, name: str, x: int, y: int, u: int, pal) -> None:
    """Simple flat props, drawn at (x, y) top-left with 'u' as the size unit."""
    light, dark = (255, 255, 255), (40, 30, 50)
    if name == "tiffin":
        for k, c in enumerate([(220, 70, 70), (240, 190, 60), (70, 160, 220)]):
            d.rounded_rectangle((x, y + (2 - k) * u * 0.55, x + u * 1.6, y + (2 - k) * u * 0.55 + u * 0.5), u * 0.15, fill=c, outline=dark, width=max(2, u // 14))
        d.arc((x + u * 0.3, y - u * 0.5, x + u * 1.3, y + u * 0.6), 180, 360, fill=dark, width=max(3, u // 12))
    elif name == "train":
        for k in range(3):
            xx = x + k * u * 2.1
            d.rounded_rectangle((xx, y, xx + u * 2.0, y + u * 1.1), u * 0.18, fill=(240, 240, 235), outline=dark, width=max(2, u // 14))
            d.rectangle((xx, y + u * 0.72, xx + u * 2.0, y + u * 0.84), fill=(60, 120, 200))
            for w in range(3):
                d.rounded_rectangle((xx + u * (0.15 + w * 0.62), y + u * 0.16, xx + u * (0.65 + w * 0.62), y + u * 0.58), u * 0.06, fill=(150, 200, 235))
        d.line((x - u, y + u * 1.25, x + u * 7, y + u * 1.25), fill=dark, width=max(3, u // 10))
    elif name == "tiles":
        colors = [(230, 80, 80), (250, 200, 70), (90, 190, 120), (80, 150, 230), (170, 110, 220), (255, 140, 60)]
        for k, c in enumerate(colors):
            xx, yy = x + (k % 3) * u * 0.9, y + (k // 3) * u * 0.9
            d.rounded_rectangle((xx, yy, xx + u * 0.8, yy + u * 0.8), u * 0.12, fill=c, outline=dark, width=max(2, u // 16))
            d.text((xx + u * 0.4, yy + u * 0.4), str(k * 7 % 9 + 1), fill=light, anchor="mm", font=None)
    elif name == "bike":
        r = u * 0.7
        for cx in (x + r, x + r * 4):
            d.ellipse((cx - r, y + r - r, cx + r, y + r + r), outline=dark, width=max(3, u // 8))
        d.line((x + r, y + r, x + r * 2.4, y - r * 0.2, x + r * 4, y + r), fill=dark, width=max(3, u // 9))
        d.line((x + r * 2.4, y - r * 0.2, x + r * 2.9, y + r), fill=dark, width=max(3, u // 9))
        d.rounded_rectangle((x + r * 1.6, y - r * 1.1, x + r * 3.2, y - r * 0.3), u * 0.1, fill=(200, 140, 70), outline=dark, width=max(2, u // 14))


def make_background(W: int, H: int, scene_idx: int, prompt: str) -> Image.Image:
    """Illustrated city backdrop, 1.5x as wide as the frame so it can drift."""
    pal = PALETTES[scene_idx % len(PALETTES)]
    BW = int(W * 1.5)
    rnd = random.Random(scene_idx * 7919 + len(prompt))
    img = _grad(BW, H, pal[0], pal[1])
    d = ImageDraw.Draw(img, "RGBA")
    sx, sy, sr = int(BW * rnd.uniform(0.3, 0.7)), int(H * 0.2), int(min(W, H) * 0.12)
    for k in (3, 2, 1):  # glow
        d.ellipse((sx - sr * (1 + k * 0.5), sy - sr * (1 + k * 0.5), sx + sr * (1 + k * 0.5), sy + sr * (1 + k * 0.5)), fill=pal[2] + (30,))
    d.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=pal[2] + (255,))
    ground = int(H * 0.62)
    for layer, (color, hmin, hmax, wmin, wmax) in enumerate([(pal[3], 0.22, 0.42, 0.06, 0.12), (pal[4], 0.14, 0.32, 0.07, 0.14)]):
        x = -int(W * 0.05)
        while x < BW:
            bw = int(W * rnd.uniform(wmin, wmax))
            bh = int(H * rnd.uniform(hmin, hmax))
            d.rectangle((x, ground - bh, x + bw, ground + 4), fill=color + (255,))
            if layer == 1:
                for wy in range(ground - bh + 22, ground - 20, 46):
                    for wx in range(x + 14, x + bw - 18, 34):
                        if rnd.random() < 0.55:
                            d.rectangle((wx, wy, wx + 14, wy + 22), fill=(255, 226, 150, 235))
            x += bw + int(W * rnd.uniform(0.0, 0.015))
    d.rectangle((0, ground, BW, H), fill=pal[5] + (255,))
    d.rectangle((0, ground, BW, ground + int(H * 0.012)), fill=pal[4] + (255,))
    prop = pick_prop(prompt)
    if prop != "none":
        u = int(min(W, H) * 0.09)
        _prop(d, prop, int(W * 0.12) + int(W * 0.25 * (scene_idx % 3)), int(H * 0.30), u, pal)
    return img.filter(ImageFilter.GaussianBlur(0.6))


def _ellipse(d, box, **kw):
    d.ellipse(box, **kw)


def draw_host(CW: int, CH: int, mouth: int, blink: bool) -> Image.Image:
    """Flat-art host (white kurta, Gandhi cap, moustache). mouth: 0 closed .. 3 wide open."""
    S = 3
    w, h = CW * S, CH * S
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def X(v):
        return v * w

    def Y(v):
        return v * h

    def box(a, b, c, e):
        return (X(a), Y(b), X(c), Y(e))

    line = max(3, w // 150)
    d.polygon([(X(.10), Y(1)), (X(.17), Y(.74)), (X(.34), Y(.66)), (X(.66), Y(.66)), (X(.83), Y(.74)), (X(.90), Y(1))], fill=KURTA, outline=KURTA_SHADE)
    d.polygon([(X(.34), Y(.66)), (X(.40), Y(1)), (X(.10), Y(1)), (X(.17), Y(.74))], fill=KURTA_SHADE)
    d.rectangle(box(.43, .55, .57, .70), fill=SKIN_SHADE)
    d.polygon([(X(.40), Y(.665)), (X(.5), Y(.81)), (X(.60), Y(.665))], fill=SKIN_SHADE)
    for yy in (.87, .94):
        _ellipse(d, box(.485, yy, .515, yy + .03), fill=(190, 190, 184))
    _ellipse(d, box(.19, .35, .27, .52), fill=SKIN_SHADE)
    _ellipse(d, box(.73, .35, .81, .52), fill=SKIN_SHADE)
    _ellipse(d, box(.24, .10, .76, .66), fill=SKIN)
    _ellipse(d, box(.22, .04, .78, .32), fill=KURTA, outline=KURTA_SHADE)  # Gandhi cap
    d.rectangle(box(.235, .255, .765, .305), fill=KURTA_SHADE)
    d.line([(X(.26), Y(.34)), (X(.26), Y(.42))], fill=(30, 24, 30), width=line * 3)  # sideburns
    d.line([(X(.74), Y(.34)), (X(.74), Y(.42))], fill=(30, 24, 30), width=line * 3)
    d.line([(X(.32), Y(.385)), (X(.44), Y(.365))], fill=(30, 24, 30), width=line * 2)  # brows
    d.line([(X(.56), Y(.365)), (X(.68), Y(.385))], fill=(30, 24, 30), width=line * 2)
    for cx in (.385, .615):
        if blink:
            d.line([(X(cx - .055), Y(.45)), (X(cx + .055), Y(.45))], fill=(30, 24, 30), width=line * 2)
        else:
            _ellipse(d, box(cx - .06, .405, cx + .06, .495), fill=(255, 255, 255), outline=(60, 40, 40), width=line)
            _ellipse(d, box(cx - .03, .418, cx + .03, .486), fill=(40, 28, 28))
            _ellipse(d, box(cx - .012, .428, cx + .008, .45), fill=(255, 255, 255))
    _ellipse(d, box(.27, .51, .36, .58), fill=(232, 138, 118))
    _ellipse(d, box(.64, .51, .73, .58), fill=(232, 138, 118))
    d.polygon([(X(.49), Y(.47)), (X(.465), Y(.54)), (X(.535), Y(.54))], fill=SKIN_SHADE)
    my = .625
    if mouth == 0:
        d.arc(box(.42, my - .05, .58, my + .03), 20, 160, fill=(110, 40, 50), width=line * 2)
    else:
        mh = (0, .025, .05, .08)[mouth]
        mw = (0, .07, .09, .10)[mouth]
        _ellipse(d, box(.5 - mw, my - .005, .5 + mw, my + mh), fill=(120, 32, 44))
        if mouth >= 2:
            _ellipse(d, box(.5 - mw * .55, my + mh * .45, .5 + mw * .55, my + mh), fill=(226, 110, 120))
    _ellipse(d, box(.34, .555, .50, .61), fill=(30, 24, 30))  # moustache
    _ellipse(d, box(.50, .555, .66, .61), fill=(30, 24, 30))
    return img.resize((CW, CH), Image.LANCZOS)


def mouth_levels(wav_bytes: bytes, fps: int, frames: int) -> list[int]:
    """0-3 mouth openness per video frame from the narration loudness."""
    try:
        with wave.open(io.BytesIO(wav_bytes)) as wf:
            rate, n = wf.getframerate(), wf.getnframes()
            raw = wf.readframes(n)
            ch = wf.getnchannels()
    except Exception:  # noqa: BLE001
        return [0] * frames
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    if ch > 1:
        samples = samples[::ch]
    win = max(1, int(rate / fps))
    rms = []
    for f in range(frames):
        seg = samples[f * win:(f + 1) * win]
        rms.append(math.sqrt(sum(s * s for s in seg) / len(seg)) if seg else 0.0)
    peak = max(rms) or 1.0
    out, prev = [], 0.0
    for r in rms:
        lvl = max(r / peak, prev * 0.6)
        prev = lvl
        out.append(0 if lvl < 0.10 else 1 if lvl < 0.30 else 2 if lvl < 0.60 else 3)
    return out


def render_scene_video(ffmpeg: str, out_path: str, W: int, H: int, fps: int, frames: int, audio_wav: bytes,
                       scene_idx: int, prompt: str, preset: str, crf: int) -> None:
    """Silent H.264 clip of the animated scene (audio and captions are added in the next FFmpeg pass)."""
    bg = make_background(W, H, scene_idx, prompt)
    portrait = H >= W
    CH = int(H * (0.50 if portrait else 0.78))
    CW = int(CH * 0.9)
    hosts = {(m, b): draw_host(CW, CH, m, b) for m in range(4) for b in (False, True)}
    levels = mouth_levels(audio_wav, fps, frames)
    cx = (W - CW) // 2
    base_y = H - CH + int(CH * 0.05)
    p = subprocess.Popen(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
         "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", out_path],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    drift = bg.width - W
    try:
        for f in range(frames):
            t = f / fps
            x0 = int(drift * (0.5 + 0.5 * math.sin(t * 0.35 + scene_idx)))
            frame = bg.crop((x0, 0, x0 + W, H))
            blink = (t % 3.1) > 2.95
            bob = int(math.sin(t * 2.2) * H * 0.006)
            sway = int(math.sin(t * 1.1) * W * 0.008)
            host = hosts[(levels[f], blink)]
            frame.paste(host, (cx + sway, base_y + bob), host)
            p.stdin.write(frame.tobytes())
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        if p.wait() != 0:
            raise RuntimeError(f"FFmpeg (cartoon frames) failed: {err[-300:]}")
    finally:
        if p.poll() is None:
            p.kill()
