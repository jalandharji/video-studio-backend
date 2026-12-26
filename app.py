import os
import uuid
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import List, Optional

import edge_tts
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageFont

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
    theme: Optional[str] = "light"
    elevenlabs_key: Optional[str] = ""
    elevenlabs_voice_id: Optional[str] = "21m00Tcm4TlvDq8ikWAM"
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


def create_scene_image(text: str, out_path: Path, theme: str = "light"):
    w, h = 720, 1280
    if theme == "dark":
        bg, fg, accent = (15, 23, 42), (255, 255, 255), (59, 130, 246)
    elif theme == "blue":
        bg, fg, accent = (29, 78, 216), (255, 255, 255), (255, 255, 255)
    else:
        bg, fg, accent = (248, 250, 252), (15, 23, 42), (37, 99, 235)

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w, 18], fill=accent)

    font = load_font(44)
    wrapped = textwrap.wrap(text.strip(), width=24)
    line_height = 64
    total_h = len(wrapped) * line_height
    y = (h - total_h) // 2

    for line in wrapped:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        x = (w - tw) // 2
        draw.text((x, y), line, font=font, fill=fg)
        y += line_height

    img.save(out_path, "PNG")


async def make_audio(text: str, out_path: Path, language: str, eleven_key: str, voice_id: str):
    if eleven_key and eleven_key.strip():
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        headers = {"xi-api-key": eleven_key.strip(), "Content-Type": "application/json"}
        payload = {"text": text, "model_id": "eleven_multilingual_v2"}
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(url, headers=headers, json=payload)
            if r.status_code == 200:
                out_path.write_bytes(r.content)
                return

    voice = "hi-IN-MadhurNeural" if language.lower().startswith("hindi") else "en-IN-NeerjaNeural"
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_path))


def get_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return max(2.0, float(res.stdout.strip()))


@app.get("/")
def health():
    return {"status": "ok", "service": "PDF Trend Lab Video Backend"}


@app.post("/render")
async def render_video(req: RenderRequest):
    if not req.scenes:
        raise HTTPException(status_code=400, detail="No scenes provided")

    job_id = str(uuid.uuid4())
    job_dir = TMP_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    try:
        clip_paths = []
        for idx, scene in enumerate(req.scenes, start=1):
            text = (scene.line or "").strip()
            if not text:
                continue

            img_path = job_dir / f"scene_{idx}.png"
            audio_path = job_dir / f"scene_{idx}.mp3"
            clip_path = job_dir / f"clip_{idx}.mp4"

            create_scene_image(text, img_path, req.theme or "light")
            await make_audio(
                text, audio_path,
                req.language or "Hindi",
                req.elevenlabs_key or "",
                req.elevenlabs_voice_id or "21m00Tcm4TlvDq8ikWAM"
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
                str(clip_path)
            ]
            subprocess.run(cmd, check=True, capture_output=True)
            img_path.unlink(missing_ok=True)
            audio_path.unlink(missing_ok=True)
            clip_paths.append(clip_path)

        if not clip_paths:
            raise HTTPException(status_code=400, detail="All scenes were empty")

        concat_file = job_dir / "clips.txt"
        concat_file.write_text("\n".join(f"file '{p}'" for p in clip_paths))

        final_mp4 = TMP_DIR / f"{job_id}.mp4"
        concat_cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-c", "copy", str(final_mp4)
        ]
        subprocess.run(concat_cmd, check=True, capture_output=True)

        return FileResponse(
            path=str(final_mp4),
            media_type="video/mp4",
            filename="video-studio-short.mp4"
        )
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=500, detail=f"FFmpeg error: {e.stderr.decode(errors='ignore')[:400]}")
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
