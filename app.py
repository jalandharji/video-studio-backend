import os
import uuid
import shutil
import subprocess
import textwrap
from io import BytesIO
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

import edge_tts
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageFont, ImageOps

app = FastAPI(title="PDF Trend Lab Video Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

TMP_DIR = Path("/tmp/video_jobs")
TMP_DIR.mkdir(parents=True, exist_ok=True)


class Scene(BaseModel):
    time: Optional[str] = ""
    line: str
    prompt: Optional[str] = ""


class RenderRequest(BaseModel):
    title: Optional[str] = "Short Video"
    language: Optional[str] = "Hindi"
    theme: Optional[str] = "dark"
    elevenlabs_key: Optional[str] = ""
    elevenlabs_voice_id: Optional[str] = "21m00Tcm4TlvDq8ikWAM"
    use_bg_images: Optional[bool] = True
    scenes: List[Scene]


def load_font(size: int):
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def get_theme_palette(theme: str):
    if theme == "blue":
        return {
            "top": (15, 23, 42),
            "bottom": (29, 78, 216),
            "accent": (250, 204, 21),
            "overlay": (15, 23, 42, 165),
            "card": (15, 23, 42, 190),
            "text": (255, 255, 255),
            "muted": (226, 232, 240),
        }
    if theme == "light":
        return {
            "top": (241, 245, 249),
            "bottom": (203, 213, 225),
            "accent": (37, 99, 235),
            "overlay": (248, 250, 252, 175),
            "card": (255, 255, 255, 225),
            "text": (15, 23, 42),
            "muted": (51, 65, 85),
        }
    # Default: modern dark Reel style
    return {
        "top": (15, 23, 42),
        "bottom": (30, 41, 59),
        "accent": (250, 204, 21),
        "overlay": (10, 15, 30, 170),
        "card": (15, 23, 42, 195),
        "text": (255, 255, 255),
        "muted": (203, 213, 225),
    }


def make_gradient_bg(w: int, h: int, top_rgb, bottom_rgb) -> Image.Image:
    base = Image.new("RGB", (w, h), top_rgb)
    draw = ImageDraw.Draw(base)
    step = 4
    for y in range(0, h, step):
        ratio = y / max(1, h - 1)
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * ratio)
        draw.rectangle([0, y, w, y + step], fill=(r, g, b))
    return base


async def fetch_topic_background(prompt: str, w: int, h: int) -> Optional[Image.Image]:
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        return None
    full_prompt = (
        f"{clean_prompt}, clean modern vertical photography, bright natural lighting, "
        f"no text, no watermark, high quality"
    )
    url = f"https://image.pollinations.ai/prompt/{quote(full_prompt)}?width={w}&height={h}&nologo=true"
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            res = await client.get(url)
            if res.status_code == 200 and res.content:
                img = Image.open(BytesIO(res.content)).convert("RGB")
                img = ImageOps.fit(img, (w, h), method=Image.Resampling.LANCZOS)
                return img
    except Exception:
        return None
    return None


def create_scene_image(
    text: str,
    out_path: Path,
    theme: str = "dark",
    title: str = "Short Video",
    scene_idx: int = 1,
    total_scenes: int = 1,
    bg_img: Optional[Image.Image] = None,
):
    w, h = 720, 1280
    pal = get_theme_palette(theme)

    if bg_img is not None:
        base = bg_img.convert("RGBA")
        overlay = Image.new("RGBA", (w, h), pal["overlay"])
        img = Image.alpha_composite(base, overlay)
    else:
        img = make_gradient_bg(w, h, pal["top"], pal["bottom"]).convert("RGBA")

    draw = ImageDraw.Draw(img)

    # Top accent line
    draw.rectangle([0, 0, w, 14], fill=pal["accent"])

    # Header badge (Title)
    badge_font = load_font(24)
    short_title = (title or "SHORT VIDEO").strip()[:28].upper()
    tb = draw.textbbox((0, 0), short_title, font=badge_font)
    bw, bh = tb[2] - tb[0] + 44, tb[3] - tb[1] + 24
    bx, by = 48, 60
    draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=16, fill=pal["accent"])
    draw.text((bx + 22, by + 10), short_title, font=badge_font, fill=(15, 23, 42))

    # Scene counter pill (right)
    scene_label = f"SCENE {scene_idx}/{total_scenes}"
    sb = draw.textbbox((0, 0), scene_label, font=badge_font)
    sw = sb[2] - sb[0] + 36
    sx = w - 48 - sw
    draw.rounded_rectangle([sx, by, sx + sw, by + bh], radius=16, fill=pal["card"], outline=pal["accent"], width=2)
    draw.text((sx + 18, by + 10), scene_label, font=badge_font, fill=pal["text"])

    # Main text card
    font = load_font(42)
    wrapped = textwrap.wrap(text.strip(), width=23)
    line_height = 64
    total_text_h = len(wrapped) * line_height
    card_pad_x = 42
    card_pad_y = 48
    card_w = w - 96
    card_h = max(220, total_text_h + card_pad_y * 2)
    cx1 = (w - card_w) // 2
    cy1 = (h - card_h) // 2 + 10
    cx2 = cx1 + card_w
    cy2 = cy1 + card_h

    card_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(card_layer)
    cdraw.rounded_rectangle(
        [cx1, cy1, cx2, cy2],
        radius=28,
        fill=pal["card"],
        outline=(255, 255, 255, 70),
        width=2,
    )
    # Small accent bar inside top of card
    cdraw.rounded_rectangle([cx1 + 40, cy1 - 6, cx1 + 160, cy1 + 6], radius=6, fill=pal["accent"])
    img = Image.alpha_composite(img, card_layer)
    draw = ImageDraw.Draw(img)

    y = cy1 + (card_h - total_text_h) // 2 - 4
    for line in wrapped:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        x = (w - tw) // 2
        # Soft shadow for readability
        draw.text((x + 2, y + 2), line, font=font, fill=(0, 0, 0, 140))
        draw.text((x, y), line, font=font, fill=pal["text"])
        y += line_height

    # Bottom progress bar
    bar_x1, bar_x2 = 56, w - 56
    bar_y1, bar_y2 = h - 96, h - 80
    progress = scene_idx / max(1, total_scenes)
    fill_x2 = int(bar_x1 + (bar_x2 - bar_x1) * progress)
    draw.rounded_rectangle([bar_x1, bar_y1, bar_x2, bar_y2], radius=8, fill=(255, 255, 255, 70))
    draw.rounded_rectangle([bar_x1, bar_y1, fill_x2, bar_y2], radius=8, fill=pal["accent"])

    # Footer brand mark
    foot_font = load_font(22)
    footer_text = "PDF Trend Lab • Video Studio"
    fb = draw.textbbox((0, 0), footer_text, font=foot_font)
    fw = fb[2] - fb[0]
    draw.text(((w - fw) // 2, h - 62), footer_text, font=foot_font, fill=pal["muted"])

    img.convert("RGB").save(out_path, "PNG", optimize=True)


async def make_audio(text: str, out_path: Path, language: str, eleven_key: str, voice_id: str):
    # Priority: user BYOK key -> server env key -> free edge-tts fallback
    active_key = (eleven_key or "").strip() or os.getenv("ELEVENLABS_API_KEY", "").strip()
    if active_key:
        vid = (voice_id or "").strip() or "21m00Tcm4TlvDq8ikWAM"
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}"
        headers = {"xi-api-key": active_key, "Content-Type": "application/json"}
        payload = {"text": text, "model_id": "eleven_multilingual_v2"}
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                r = await client.post(url, headers=headers, json=payload)
                if r.status_code == 200 and r.content:
                    out_path.write_bytes(r.content)
                    return
        except Exception:
            pass

    voice = "hi-IN-MadhurNeural" if language.lower().startswith("hindi") else "en-IN-NeerjaNeural"
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_path))


def get_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return max(2.0, float(res.stdout.strip()))


@app.get("/")
def health():
    return {
        "status": "ok",
        "service": "PDF Trend Lab Video Backend",
        "features": ["topic-bg-image", "reel-overlay", "elevenlabs-fallback"],
    }


@app.post("/render")
async def render_video(req: RenderRequest):
    valid_scenes = [s for s in req.scenes if (s.line or "").strip()]
    if not valid_scenes:
        raise HTTPException(status_code=400, detail="No valid scenes provided")

    job_id = str(uuid.uuid4())
    job_dir = TMP_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    total = len(valid_scenes)

    try:
        clip_paths = []
        for idx, scene in enumerate(valid_scenes, start=1):
            text = scene.line.strip()
            img_prompt = (scene.prompt or "").strip() or text

            img_path = job_dir / f"scene_{idx}.png"
            audio_path = job_dir / f"scene_{idx}.mp3"
            clip_path = job_dir / f"clip_{idx}.mp4"

            bg_img = None
            if req.use_bg_images:
                bg_img = await fetch_topic_background(img_prompt, 720, 1280)

            create_scene_image(
                text=text,
                out_path=img_path,
                theme=req.theme or "dark",
                title=req.title or "Short Video",
                scene_idx=idx,
                total_scenes=total,
                bg_img=bg_img,
            )
            bg_img = None  # free RAM immediately

            await make_audio(
                text,
                audio_path,
                req.language or "Hindi",
                req.elevenlabs_key or "",
                req.elevenlabs_voice_id or "21m00Tcm4TlvDq8ikWAM",
            )
            dur = get_audio_duration(audio_path)

            cmd = [
                "ffmpeg", "-y",
                "-loop", "1", "-framerate", "10", "-i", str(img_path),
                "-i", str(audio_path),
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
                "-threads", "1", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k",
                "-pix_fmt", "yuv420p",
                "-shortest", "-t", f"{dur:.2f}",
                str(clip_path),
            ]
            subprocess.run(cmd, check=True, capture_output=True)
            img_path.unlink(missing_ok=True)
            audio_path.unlink(missing_ok=True)
            clip_paths.append(clip_path)

        concat_file = job_dir / "clips.txt"
        concat_file.write_text("\n".join(f"file '{p}'" for p in clip_paths))

        final_mp4 = TMP_DIR / f"{job_id}.mp4"
        concat_cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-c", "copy", str(final_mp4),
        ]
        subprocess.run(concat_cmd, check=True, capture_output=True)

        return FileResponse(
            path=str(final_mp4),
            media_type="video/mp4",
            filename="video-studio-short.mp4",
        )
    except subprocess.CalledProcessError as e:
        raise HTTPException(
            status_code=500,
            detail=f"FFmpeg error: {e.stderr.decode(errors='ignore')[:400]}",
        )
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
