#!/usr/bin/env python3
"""Render reels, motion graphics, text animations and slow-motion clips with FFmpeg.

Usage: python3 render.py [jobs.json]   or   python3 render.py --from-env

Each job has a "type" (text, motion, reel, slowmo) and an "output".
text and motion take an optional "style": neon, sunset, ocean, gold or minimal.
"duration" is in seconds ("50") or minutes:seconds ("2:30"); default 50 seconds, maximum 30 minutes.
reel and slowmo also need an "input" video; if it is missing the job is skipped.
"""
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

W, H, FPS = 1080, 1920, 30  # vertical 9:16, the reel format
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
       "-pix_fmt", "yuv420p", "-movflags", "+faststart"]

# bg = three gradient colours, glow = soft moving light, accent = bar and highlighted line
THEMES = {
    "neon":    dict(bg=("0x0b0b1e", "0x4b1fa8", "0x00a8e8"), glow="0x8a5cff", accent="0x00ffd0", text="white"),
    "sunset":  dict(bg=("0xff512f", "0xdd2476", "0x7b2ff7"), glow="0xffb347", accent="0xffe66d", text="white"),
    "ocean":   dict(bg=("0x0f2027", "0x1f5f7a", "0x00b4db"), glow="0x7df9ff", accent="0xfff275", text="white"),
    "gold":    dict(bg=("0x0d0d0d", "0x2b2110", "0x5a4310"), glow="0xffc857", accent="0xffd166", text="white"),
    "minimal": dict(bg=("0xf8f4ec", "0xe9e2d3", "0xf3d9c4"), glow="0xffffff", accent="0xe4572e", text="0x1a1a1a", shadow="black@0.10"),
}
DEFAULT_STYLE = "neon"

DEFAULT_SECONDS = 50      # video length when nothing is chosen
MAX_SECONDS = 30 * 60     # longest video allowed: 30 minutes
SLIDE_AFTER = 15          # text videos longer than this show one line at a time

LATIN_FONTS = [("Montserrat", "ExtraBold"), ("Montserrat", "Bold"), ("Poppins", "Bold")]
DEVANAGARI_FONTS = [("Noto Sans Devanagari", "Bold"), ("Noto Sans Devanagari", "Regular"),
                    ("Lohit Devanagari", "Regular")]


def parse_seconds(value, default=DEFAULT_SECONDS):
    """'50', '90.5' or '2:30' (minutes:seconds) -> seconds, kept between 1 second and 30 minutes."""
    try:
        text = str(value).strip()
        if ":" in text:
            minutes, _, seconds = text.partition(":")
            secs = int(minutes) * 60 + float(seconds or 0)
        else:
            secs = float(text)
    except ValueError:
        return default
    if secs != secs:  # 'nan'
        return default
    if secs > MAX_SECONDS:
        print(f"{secs:.0f} seconds is over the 30 minute limit, using {MAX_SECONDS} seconds")
    return min(max(secs, 1.0), MAX_SECONDS)


def encoder(dur=0):
    """Long videos use a faster preset and slightly lower quality to keep file size and render time sane."""
    if dur > 120:
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    return ENC


def run(cmd):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


@functools.lru_cache(maxsize=None)
def find_font(candidates, allow_variable=False):
    """First installed font from (family, style) pairs, or None. Variable fonts render thin, so skip them."""
    for family, style in candidates:
        try:
            out = subprocess.run(["fc-match", "-f", "%{file}|%{family}", f"{family}:style={style}"],
                                 capture_output=True, text=True).stdout
        except OSError:
            return None
        path, _, found = out.partition("|")
        if family.lower() in found.lower() and Path(path).exists() and (allow_variable or "[" not in path):
            return path
    return None


def font_for(text):
    if re.search(r"[\u0900-\u097F]", text):  # Hindi / Marathi (Devanagari)
        return find_font(tuple(DEVANAGARI_FONTS), True) or find_font(tuple(LATIN_FONTS)) or DEJAVU
    return find_font(tuple(LATIN_FONTS)) or DEJAVU


def wrap(text, size, max_w):
    chars = max(6, int(max_w / (size * 0.62)))
    return textwrap.fill(text, width=chars, break_long_words=False)


def pop_text(file, font, size, color, cy, t0, d=0.7, shadow="black@0.35", extra="", t_end=None):
    """drawtext that pops up from below with a small overshoot while fading in."""
    p = f"min(1,max(0,(t-{t0})/{d}))"
    q = f"({p}-1)"
    ease = f"(1+2.70158*pow({q},3)+1.70158*pow({q},2))"  # ease-out-back
    alpha = f"min(1,{p}*2)"
    if t_end is not None:  # fade out at the end and skip drawing outside the slide
        alpha += f"*min(1,max(0,({t_end:.2f}-t)/0.4))"
        extra += f":enable='between(t,{t0 - 0.05:.2f},{t_end:.2f})'"
    return (f"drawtext=fontfile='{font}':textfile='{file}':expansion=none:fontsize={size}"
            f":fontcolor={color}"
            f":shadowcolor={shadow}:shadowx=4:shadowy=6"
            f":x=(w-text_w)/2:y='{cy:.0f}-text_h/2+110*(1-{ease})':alpha='{alpha}'{extra}")


PITCH = 1.18  # line height as a multiple of the font size


def text_block(tmp, tag, text, font, size, color, cy, t0, shadow="black@0.35", extra="", t_end=None):
    """One drawtext per wrapped line, spaced evenly around cy, so line gaps never depend on the font."""
    lines = text.split("\n")
    pitch = size * PITCH
    top = cy - len(lines) * pitch / 2
    out = []
    for k, line in enumerate(lines):
        f = tmp / f"{tag}_{k}.txt"
        f.write_text(line, encoding="utf-8")
        out.append(pop_text(f, font, size, color, top + (k + 0.5) * pitch, t0 + k * 0.06,
                            shadow=shadow, extra=extra, t_end=t_end))
    return out


def glow(label, color, size):
    """Soft round light with transparent edges. Drawn once, then looped (much faster than per frame)."""
    return (f"color=c={color}:s={size}x{size}:d=0.04:r=25,format=rgba,"
            f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
            f"a='255*pow(max(0,1-hypot(X-W/2,Y-H/2)/(W/2)),2)*0.55',"
            f"loop=loop=-1:size=1,setpts=N/{FPS}/TB,fps={FPS}[{label}]")


def scene_job(output, tmp, specs, style, dur, bar_w=260, slides=False):
    """Text over a moving gradient with drifting lights and an accent bar.

    Stack mode: all blocks share the screen and pop in one after another.
    Slides mode: one block at a time, each gets an equal share of the video.
    """
    th = THEMES.get(style, THEMES[DEFAULT_STYLE])
    shadow = th.get("shadow", "black@0.35")
    max_w = W * 0.84

    items = []
    for s_ in specs:
        size = s_["size"]
        while True:  # shrink until the longest word fits the width
            text = wrap(s_["text"], size, max_w)
            if max(len(w) for w in text.split()) * size * 0.62 <= max_w or size <= 36:
                break
            size -= 4
        items.append(dict(text=text, size=size, h=(text.count("\n") + 1) * size * PITCH,
                          color=s_.get("color") or th["text"], t0=s_["t0"]))

    draws, bars = [], []  # bars: (sweep start, visible from, visible until, y)
    gap = 60
    if slides:
        slot = dur / len(items)
        cy = H * 0.47
        for n, it in enumerate(items):
            a, b = n * slot, (n + 1) * slot
            font = font_for(it["text"])
            print(f"font: {font}")
            draws += text_block(tmp, f"slide{n}", it["text"], font, it["size"], it["color"],
                                cy, a + 0.2, shadow=shadow, t_end=b)
            bars.append((a + 0.5, a, b - 0.4, int(cy + it["h"] / 2 + 45)))
    else:
        total = sum(i["h"] for i in items) + gap * (len(items) - 1)
        y = H * 0.47 - total / 2
        dur = max(dur, items[-1]["t0"] + 2.4)
        for n, it in enumerate(items):
            font = font_for(it["text"])
            print(f"font: {font}")
            draws += text_block(tmp, f"block{n}", it["text"], font, it["size"], it["color"],
                                y + it["h"] / 2, it["t0"], shadow=shadow)
            y += it["h"] + gap
        bars.append((items[-1]["t0"] + 0.5, 0, None, int(y - gap + 45)))

    c0, c1, c2 = th["bg"]
    graph = (
        f"gradients=s={W}x{H}:c0={c0}:c1={c1}:c2={c2}:nb_colors=3:x0=0:y0=0:x1={W}:y1={H}"
        f":speed=0.02:d={dur}:r={FPS},format=yuv420p[bg];"
        + glow("g1", th["glow"], 760) + ";"
        + glow("g2", th["glow"], 560) + ";"
        "[bg][g1]overlay=x='W*0.28+240*sin(t*0.7)-w/2':y='H*0.28+200*cos(t*0.5)-h/2'[a];"
        "[a][g2]overlay=x='W*0.75+200*cos(t*0.6)-w/2':y='H*0.72+240*sin(t*0.45)-h/2'[b];"
    )
    prev = "b"
    for k, (sweep_from, show_from, show_to, by) in enumerate(bars):
        sweep = f"(1-pow(1-min(1,max(0,(t-{sweep_from:.2f})/0.8)),3))"
        enable = f":enable='between(t,{show_from:.2f},{show_to:.2f})'" if show_to is not None else ""
        graph += (f"color=c={th['accent']}:s={bar_w}x12:d={dur}:r={FPS}[bar{k}];"
                  f"[{prev}][bar{k}]overlay=x='-{bar_w}+({(W - bar_w) / 2}+{bar_w})*{sweep}':y={by}{enable}[s{k}];")
        prev = f"s{k}"
    graph += f"[{prev}]{','.join(draws)},fade=t=out:st={dur - 0.5}:d=0.5,format=yuv420p[v]"

    print(f"rendering {dur:.0f} seconds ({'slides' if slides else 'stack'} mode)")
    run(["ffmpeg", "-y", "-filter_complex", graph, "-map", "[v]", "-t", dur, *encoder(dur), output])


def text_job(job, tmp):
    lines = job["lines"]
    th = THEMES.get(job.get("style"), THEMES[DEFAULT_STYLE])
    size = job.get("size", 112)
    step = job.get("step", 0.8)
    dur = parse_seconds(job.get("duration"))
    slides = len(lines) > 1 and dur > SLIDE_AFTER  # long video: one line at a time
    specs = []
    for i, line in enumerate(lines):
        # in stack mode the last line gets the accent colour
        last = i == len(lines) - 1 and len(lines) > 1 and not slides
        specs.append(dict(text=line, size=size, color=th["accent"] if last else th["text"],
                          t0=0.3 + i * step))
    scene_job(job["output"], tmp, specs, job.get("style"), dur, slides=slides)


def motion_job(job, tmp):
    th = THEMES.get(job.get("style"), THEMES[DEFAULT_STYLE])
    specs = [dict(text=job["title"], size=job.get("size", 130), color=th["text"], t0=0.4)]
    if job.get("subtitle"):
        specs.append(dict(text=job["subtitle"], size=52, color=th["accent"], t0=1.2))
    scene_job(job["output"], tmp, specs, job.get("style"), parse_seconds(job.get("duration")), bar_w=420)


def reel_job(job, tmp):
    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS}"
    if job.get("caption"):
        text = wrap(job["caption"], 60, W * 0.8)
        vf += "," + ",".join(text_block(tmp, "caption", text, font_for(text), 60, "white", H * 0.76, 0.5,
                                        extra=":box=1:boxcolor=black@0.5:boxborderw=22"))

    cmd = ["ffmpeg", "-y"]
    if "start" in job:
        cmd += ["-ss", job["start"]]
    cmd += ["-i", job["input"]]
    length = parse_seconds(job["duration"]) if "duration" in job else 0
    if length:
        cmd += ["-t", length]
    run(cmd + ["-vf", vf, *encoder(length), "-c:a", "aac", "-b:a", "192k", job["output"]])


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
    style = (env("VIDEO_STYLE") or DEFAULT_STYLE).strip()
    clip = "assets/" + (env("VIDEO_CLIP") or "clip.mp4").strip()

    def number(name, default):
        try:
            return float(env(name) or default)
        except ValueError:
            return default

    duration = env("VIDEO_DURATION") or DEFAULT_SECONDS
    out = f"out/{kind}.mp4"

    if kind == "text":
        lines = [x.strip() for x in text.split("|") if x.strip()] or ["Your text here"]
        return [{"type": "text", "output": out, "lines": lines, "duration": duration, "style": style}]
    if kind == "motion":
        return [{"type": "motion", "output": out, "title": text or "YOUR BRAND",
                 "subtitle": subtitle, "duration": duration, "style": style}]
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
