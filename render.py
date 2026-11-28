#!/usr/bin/env python3
"""Render reels, motion graphics, text animations and slow-motion clips with FFmpeg.

Usage: python3 render.py [jobs.json]   or   python3 render.py --from-env

Each entry in the jobs file has a "type" (reel, slowmo, text, motion) and an "output".
reel and slowmo also need an "input" video; if it is missing the job is skipped.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

W, H, FPS = 1080, 1920, 30  # vertical 9:16, the reel format
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
       "-pix_fmt", "yuv420p", "-movflags", "+faststart"]


def run(cmd):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


def write_text(folder, name, text):
    """Text goes through a file so quotes and colons never break the filter string."""
    path = folder / f"{name}.txt"
    path.write_text(text, encoding="utf-8")
    return path


def anim_text(file, size, color, y, t0, d=0.6):
    """drawtext filter that fades in and slides up with an ease-out curve."""
    p = f"min(1,max(0,(t-{t0})/{d}))"
    ease = f"(1-pow(1-{p},3))"
    return (f"drawtext=fontfile={FONT}:textfile={file}:fontsize={size}:fontcolor={color}"
            f":x=(w-text_w)/2:y='{y}-text_h/2+60*(1-{ease})':alpha='{p}'")


def text_job(job, tmp):
    lines = job["lines"]
    dur = job.get("duration", 6)
    step = job.get("step", 0.8)
    size = job.get("size", 90)
    color = job.get("color", "white")
    bg = job.get("bg", "0x111111")
    gap = int(size * 1.5)
    top = H / 2 - (len(lines) - 1) * gap / 2

    filters = [anim_text(write_text(tmp, f"line{i}", line), size, color,
                         top + i * gap, i * step)
               for i, line in enumerate(lines)]
    filters.append(f"fade=t=out:st={dur - 0.5}:d=0.5")

    run(["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"color=c={bg}:s={W}x{H}:d={dur}:r={FPS}",
         "-vf", ",".join(filters), *ENC, job["output"]])


def motion_job(job, tmp):
    dur = job.get("duration", 6)
    bg = job.get("bg", "0x0f172a")
    accent = job.get("accent", "0xf97316")
    title = write_text(tmp, "title", job["title"])
    sub = write_text(tmp, "subtitle", job.get("subtitle", ""))

    sweep = "(1-pow(1-min(1,t/1.2),3))"  # accent bar sweeps in from the left
    graph = (
        f"color=c={bg}:s={W}x{H}:d={dur}:r={FPS}[bg];"
        f"color=c={accent}:s={W}x14:d={dur}:r={FPS}[bar];"
        f"[bg][bar]overlay=x='-w+(W+w)*{sweep}':y={H // 2 + 20}[v1];"
        f"[v1]{anim_text(title, 110, 'white', H // 2 - 80, 0.4)},"
        f"{anim_text(sub, 48, 'white@0.8', H // 2 + 130, 1.1)},"
        f"fade=t=out:st={dur - 0.5}:d=0.5[v]"
    )
    run(["ffmpeg", "-y", "-filter_complex", graph, "-map", "[v]", *ENC, job["output"]])


def reel_job(job, tmp):
    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS}"
    if job.get("caption"):
        cap = write_text(tmp, "caption", job["caption"])
        vf += (f",drawtext=fontfile={FONT}:textfile={cap}:fontsize=64:fontcolor=white"
               f":box=1:boxcolor=black@0.5:boxborderw=24:x=(w-text_w)/2:y=h*0.78")

    cmd = ["ffmpeg", "-y"]
    if "start" in job:
        cmd += ["-ss", job["start"]]
    cmd += ["-i", job["input"]]
    if "duration" in job:
        cmd += ["-t", job["duration"]]
    run(cmd + ["-vf", vf, *ENC, "-c:a", "aac", "-b:a", "192k", job["output"]])


def slowmo_job(job, tmp):
    factor = job.get("factor", 4)  # 4 = four times slower
    fps = job.get("fps", 60)
    vf = f"setpts={factor}*PTS"
    if job.get("smooth", True):
        # motion-compensated interpolation; slower to render but much smoother
        vf += f",minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
    else:
        vf += f",fps={fps}"
    run(["ffmpeg", "-y", "-i", job["input"], "-vf", vf, "-an", *ENC, job["output"]])


def jobs_from_env():
    """Build one job from the 'Run workflow' form fields (passed as environment variables)."""
    env = os.environ.get
    kind = env("VIDEO_TYPE") or "text"
    text = (env("VIDEO_TEXT") or "").strip()
    subtitle = (env("VIDEO_SUBTITLE") or "").strip()
    clip = "assets/" + (env("VIDEO_CLIP") or "clip.mp4").strip()

    def number(name, default):
        try:
            return float(env(name) or default)
        except ValueError:
            return default

    duration = number("VIDEO_DURATION", 6)
    out = f"out/{kind}.mp4"

    if kind == "text":
        lines = [x.strip() for x in text.split("|") if x.strip()] or ["Your text here"]
        duration = max(duration, len(lines) * 0.8 + 1.5)  # enough time for every line
        return [{"type": "text", "output": out, "lines": lines, "duration": duration}]
    if kind == "motion":
        return [{"type": "motion", "output": out, "title": text or "YOUR BRAND",
                 "subtitle": subtitle, "duration": duration}]
    if kind == "reel":
        job = {"type": "reel", "input": clip, "output": out, "duration": duration}
        if text:
            job["caption"] = text
        return [job]
    if kind == "slowmo":
        return [{"type": "slowmo", "input": clip, "output": out, "factor": number("VIDEO_FACTOR", 4)}]
    print(f"unknown video type {kind!r}")
    sys.exit(1)


HANDLERS = {"text": text_job, "motion": motion_job, "reel": reel_job, "slowmo": slowmo_job}


def main():
    args = sys.argv[1:]
    if "--from-env" in args:
        jobs = jobs_from_env()
    else:
        jobs_file = args[0] if args else "jobs.json"
        jobs = json.loads(Path(jobs_file).read_text(encoding="utf-8"))
    failed = 0

    with tempfile.TemporaryDirectory() as root:
        for n, job in enumerate(jobs, 1):
            kind = job.get("type")
            if kind not in HANDLERS:
                print(f"[{n}] unknown type {kind!r}, skipping")
                failed += 1
                continue
            if "input" in job and not Path(job["input"]).exists():
                print(f"[{n}] {job['input']} not found, skipping")
                continue

            folder = Path(root) / str(n)
            folder.mkdir()
            Path(job["output"]).parent.mkdir(parents=True, exist_ok=True)
            try:
                HANDLERS[kind](job, folder)
                print(f"[{n}] done: {job['output']}")
            except subprocess.CalledProcessError as err:
                print(f"[{n}] FFmpeg failed: {err}")
                failed += 1

    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
