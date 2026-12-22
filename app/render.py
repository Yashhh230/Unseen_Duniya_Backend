"""FFmpeg renderer: one clip per scene (slow zoom on the still + narration + burned-in Hindi captions), then concat."""
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import get_settings

ASPECTS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}
QUALITY = {  # name: (scale divisor, fps, x264 preset, crf)
    "full": (1, 30, "medium", 20),
    "draft": (2, 15, "ultrafast", 30),
}
PAD_SEC = 0.35  # breathing room after each line of narration


@dataclass
class SceneInput:
    image: bytes | None
    image_ext: str
    audio: bytes
    audio_sec: float
    narration: str
    prompt: str = ""  # English visual prompt; the cartoon style uses it to pick a backdrop prop


class RenderError(RuntimeError):
    pass


def ffmpeg_exe() -> str:
    s = get_settings()
    if s.ffmpeg_path:
        return s.ffmpeg_path
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        found = shutil.which("ffmpeg")
        if found:
            return found
        raise RenderError("FFmpeg not found. pip install imageio-ffmpeg or set FFMPEG_PATH")


def presenter_badge(size: int) -> bytes | None:
    """Round presenter photo with a gold ring (PNG), or None when disabled or missing."""
    import io

    from PIL import Image, ImageDraw

    s = get_settings()
    if not s.presenter_overlay:
        return None
    path = Path(s.presenter_image) if s.presenter_image else Path(__file__).resolve().parents[2] / "frontend" / "public" / "presenter.jpg"
    if not path.is_file():
        return None
    im = Image.open(path).convert("RGB")
    w, h = im.size
    side = min(w, h)
    top = int((h - side) * 0.15)  # headshots: keep the face, trim the chest
    im = im.crop(((w - side) // 2, top, (w - side) // 2 + side, top + side)).resize((size * 2, size * 2), Image.LANCZOS)
    ring = size // 14 * 2
    out = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    d.ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=(245, 185, 66, 255))
    mask = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(mask).ellipse((ring, ring, size * 2 - ring - 1, size * 2 - ring - 1), fill=255)
    out.paste(im, (0, 0), mask)
    buf = io.BytesIO()
    out.resize((size, size), Image.LANCZOS).save(buf, "PNG")
    return buf.getvalue()


def _ass_time(t: float) -> str:
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def split_caption_lines(text: str, max_words: int = 9) -> list[str]:
    words = text.split()
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)] or [""]


def build_ass(text: str, duration: float, width: int, height: int, font_name: str, look: str = "") -> str:
    """Captions timed proportionally to word count across the scene's duration."""
    big, top = look == "big", look == "top"
    lines = split_caption_lines(text, 3 if big else 7 if top else 9)
    total = sum(max(1, len(l.split())) for l in lines)
    size = max(24, height // (24 if big else 40 if top else 20))
    margin = int(height * (0.09 if big else 0.045 if top else 0.083))
    bold, color, outline = (-1, "&H0000E0FF", 6) if big else (-1, "&H00FFFFFF", 3) if top else (0, "&H00FFFFFF", 3)
    align = 8 if top else 2  # top-centre subtitle like the reference Shorts
    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,Italic,Underline,"
        "StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        "Style: Default,%s,%d,%s,&H00000000,&H80000000,%d,0,0,0,100,100,0,0,1,%d,1,%d,%d,%d,%d,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    ) % (width, height, font_name, size, color, bold, outline, align, width // 12, width // 12, margin)
    t, events = 0.0, []
    for l in lines:
        d = duration * max(1, len(l.split())) / total
        safe = l.replace("\\", "").replace("{", "(").replace("}", ")")
        events.append(f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + d)},Default,,0,0,0,,{safe}")
        t += d
    return head + "\n".join(events) + "\n"


def _run(cmd: list[str], cwd: Path, what: str):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join(p.stderr.strip().splitlines()[-6:])
        raise RenderError(f"FFmpeg failed ({what}): {tail}")
    return p


def probe(exe: str, path: Path) -> dict:
    p = subprocess.run([exe, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", p.stderr)
    if not m:
        raise RenderError("Could not read output duration")
    return {"duration": int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]),
            "video": " Video: h264" in p.stderr, "audio": " Audio: aac" in p.stderr}


def render_video(scenes: list[SceneInput], aspect: str, quality: str, on_progress=None, style: str = "stills") -> tuple[bytes, dict]:
    """Returns (mp4 bytes, info dict with width/height/fps/duration_sec/qa)."""
    if aspect not in ASPECTS or quality not in QUALITY:
        raise RenderError("Unsupported aspect or quality")
    if not scenes:
        raise RenderError("No scenes to render")
    s = get_settings()
    exe = ffmpeg_exe()
    div, fps, preset, crf = QUALITY[quality]
    W, H = ASPECTS[aspect][0] // div, ASPECTS[aspect][1] // div
    font_src = Path(s.caption_font_file)

    with tempfile.TemporaryDirectory(prefix="render_") as tmp_s:
        tmp = Path(tmp_s)
        have_font = font_src.is_file()
        if have_font:
            shutil.copy(font_src, tmp / "caption_font.ttf")  # relative paths avoid Windows drive-letter escaping in filters
            bold_src = font_src.with_name(font_src.stem + "B" + font_src.suffix)  # e.g. NirmalaB.ttf for bold captions
            if bold_src.is_file():
                shutil.copy(bold_src, tmp / "caption_font_bold.ttf")
        cartoon = style == "cartoon"
        portrait = H > W
        badge = None if cartoon else presenter_badge(H // 9 if portrait else H // 4)
        if badge:
            (tmp / "presenter.png").write_bytes(badge)
        parts, expected = [], 0.0
        for i, sc in enumerate(scenes, start=1):
            dur = round(sc.audio_sec + PAD_SEC, 3)
            expected += dur
            (tmp / f"aud{i}.wav").write_bytes(sc.audio)
            (tmp / f"sub{i}.ass").write_text(build_ass(sc.narration, dur, W, H, s.caption_font_name, "big" if cartoon and H > W else "top" if H > W else ""), encoding="utf-8")
            frames = max(1, int(dur * fps))
            if cartoon:
                from .cartoon import render_scene_video

                cfps = min(fps, 24)
                render_scene_video(exe, str(tmp / f"anim{i}.mp4"), W, H, cfps, max(1, int(dur * cfps)), sc.audio, i - 1, sc.prompt, preset, crf)
                out = f"scene{i}.mp4"
                vf = f"subtitles=sub{i}.ass" + (":fontsdir=." if have_font else "")
                _run([exe, "-y", "-hide_banner", "-loglevel", "error", "-i", f"anim{i}.mp4", "-i", f"aud{i}.wav",
                      "-filter_complex", f"[0:v]{vf},fps={fps}[v];[1:a]apad=pad_dur={PAD_SEC}[a]", "-map", "[v]", "-map", "[a]", "-t", f"{dur}",
                      "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(fps),
                      "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", out], tmp, f"scene {i} captions")
                parts.append(out)
                if on_progress:
                    on_progress(int(i / (len(scenes) + 1) * 100))
                continue
            (tmp / f"img{i}.{sc.image_ext}").write_bytes(sc.image)
            # upscale first so the slow zoom stays smooth, then zoompan, then captions, then the presenter badge
            bg = (
                f"[0:v]scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
                f"zoompan=z='min(1+0.12*on/{frames},1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={fps},"
                f"subtitles=sub{i}.ass" + (":fontsdir=." if have_font else "")
            )
            if badge:
                fc = f"{bg}[bg];[bg][2:v]overlay={(f"{W // 20}:H-h-{H // 7}") if portrait else (f"W-w-{H // 24}:{H // 24}")}:format=auto[v];[1:a]apad=pad_dur={PAD_SEC}[a]"
            else:
                fc = f"{bg}[v];[1:a]apad=pad_dur={PAD_SEC}[a]"
            out = f"scene{i}.mp4"
            cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-t", f"{dur}", "-i", f"img{i}.{sc.image_ext}", "-i", f"aud{i}.wav"]
            if badge:
                cmd += ["-loop", "1", "-t", f"{dur}", "-i", "presenter.png"]
            cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{dur}",
                    "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(fps),
                    "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", out]
            _run(cmd, tmp, f"scene {i}")
            parts.append(out)
            if on_progress:
                on_progress(int(i / (len(scenes) + 1) * 100))
        (tmp / "list.txt").write_text("".join(f"file '{p}'\n" for p in parts), encoding="utf-8")
        _run([exe, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
              "-c", "copy", "-movflags", "+faststart", "final.mp4"], tmp, "concat")
        final = tmp / "final.mp4"
        info = probe(exe, final)
        actual = info["duration"]
        data = final.read_bytes()

    qa = {
        "duration_ok": abs(actual - expected) <= 1.0 + 0.02 * len(scenes),
        "expected_sec": round(expected, 2), "actual_sec": round(actual, 2),
        "has_video_h264": info["video"], "has_audio_aac": info["audio"], "scenes": len(scenes), "captions_font": "found" if have_font else "missing (default font used; Hindi may not render)",
        "size_ok": len(data) > 10_000, "presenter_badge": bool(badge), "style": style,
    }
    return data, {"width": W, "height": H, "fps": fps, "duration_sec": actual, "qa": qa}
