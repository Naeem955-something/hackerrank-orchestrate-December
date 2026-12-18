"""ARank showcase-video renderer.

Builds a 1080p narrated demo of the ARank deterministic campaign-plan agent.
Narration: edge-tts (en-US-AriaNeural). Visuals: PIL animation layers
(drifting glows, particles, scanlines, terminal typing). Encode: ffmpeg.

All terminal/scene content is REAL output captured from running the project
(see ../captures). Nothing is fabricated.
"""

from __future__ import annotations

import asyncio
import math
import random
import subprocess
import sys
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
VOICE_DIR = ROOT / "voice"
FRAME_W, FRAME_H = 1920, 1080
FPS = 30
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
VOICE = "en-US-AriaNeural"
RATE = "+6%"
LEAD_IN = 0.5          # silence before scene 1
TAIL_PAD = 0.45        # silence appended to every scene

FONTS = Path("C:/Windows/Fonts")
F_TITLE = FONTS / "segoeuib.ttf"
F_SEMI = FONTS / "seguisb.ttf"
F_BODY = FONTS / "segoeui.ttf"
F_MONO = FONTS / "consola.ttf"
F_MONO_B = FONTS / "consolab.ttf"


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


# palette
BG_TOP = (11, 16, 38)
BG_BOT = (5, 7, 15)
CYAN = (70, 227, 208)
VIOLET = (139, 92, 246)
AMBER = (251, 191, 36)
GREEN = (52, 211, 153)
TEXT = (232, 236, 247)
MUTED = (139, 147, 181)
DIM = (96, 104, 138)


# --------------------------------------------------------------------------
# background layers
# --------------------------------------------------------------------------
def build_base() -> Image.Image:
    base = Image.new("RGBA", (FRAME_W, FRAME_H), BG_BOT + (255,))
    d = ImageDraw.Draw(base)
    for y in range(FRAME_H):
        t = y / (FRAME_H - 1)
        r = int(BG_TOP[0] * (1 - t) + BG_BOT[0] * t)
        g = int(BG_TOP[1] * (1 - t) + BG_BOT[1] * t)
        b = int(BG_TOP[2] * (1 - t) + BG_BOT[2] * t)
        d.line([(0, y), (FRAME_W, y)], fill=(r, g, b, 255))
    # faint grid
    grid = Image.new("RGBA", (FRAME_W, FRAME_H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    step = 60
    for x in range(0, FRAME_W + 1, step):
        gd.line([(x, 0), (x, FRAME_H)], fill=(70, 90, 160, 16))
    for y in range(0, FRAME_H + 1, step):
        gd.line([(0, y), (FRAME_W, y)], fill=(70, 90, 160, 16))
    base.alpha_composite(grid)
    return base


def make_glow(radius: int, color: tuple[int, int, int], alpha: int = 150) -> Image.Image:
    s = radius * 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    steps = 48
    for i in range(steps, 0, -1):
        r = radius * i / steps
        a = int(alpha * (1 - i / steps) ** 2)
        d.ellipse([radius - r, radius - r, radius + r, radius + r], fill=color + (a,))
    return img.filter(ImageFilter.GaussianBlur(radius * 0.18))


def build_scanlines() -> Image.Image:
    sc = Image.new("RGBA", (FRAME_W, FRAME_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(sc)
    for y in range(0, FRAME_H, 3):
        d.line([(0, y), (FRAME_W, y)], fill=(0, 0, 0, 26))
    return sc


GLOWS = [
    # (sprite, base_x, base_y, ax, ay, sx, sy, phase)
    (make_glow(430, CYAN, 120), 300, 240, 70, 50, 0.16, 0.21, 0.0),
    (make_glow(500, VIOLET, 130), 1620, 820, 80, 60, 0.13, 0.19, 1.2),
    (make_glow(360, AMBER, 90), 1500, 200, 60, 40, 0.21, 0.17, 2.4),
    (make_glow(380, VIOLET, 90), 380, 900, 70, 55, 0.18, 0.14, 3.1),
]

PARTICLES = [
    (random.Random(i).randint(0, FRAME_W), random.Random(i + 999).randint(0, FRAME_H),
     random.Random(i + 77).uniform(0.25, 0.9), random.Random(i + 55).uniform(6, 22),
     random.Random(i + 33).choice([CYAN, VIOLET, AMBER, TEXT]))
    for i in range(85)
]


def fx_layer(t: float) -> Image.Image:
    fx = Image.new("RGBA", (FRAME_W, FRAME_H), (0, 0, 0, 0))
    for sprite, bx, by, ax, ay, sx, sy, ph in GLOWS:
        x = int(bx + ax * math.sin(2 * math.pi * sx * t + ph))
        y = int(by + ay * math.cos(2 * math.pi * sy * t + ph))
        fx.paste(sprite, (x - sprite.width // 2, y - sprite.height // 2), sprite)
    return fx


def draw_particles(d: ImageDraw.ImageDraw, t: float) -> None:
    for (px, py, speed, size, col) in PARTICLES:
        y = (py - t * speed * 6) % FRAME_H
        x = (px + 14 * math.sin(2 * math.pi * 0.07 * t + py)) % FRAME_W
        a = 60 + int(60 * (0.5 + 0.5 * math.sin(2 * math.pi * 0.4 * t + px)))
        d.ellipse([x, y, x + size * 0.4, y + size * 0.4], fill=col + (a,))


# --------------------------------------------------------------------------
# drawing helpers
# --------------------------------------------------------------------------
def text(d, xy, s, f, fill=TEXT, anchor="la", shadow=True):
    x, y = xy
    if shadow:
        d.text((x + 2, y + 2), s, font=f, fill=(0, 0, 0, 150), anchor=anchor)
    d.text((x, y), s, font=f, fill=fill + (255,) if len(fill) == 3 else fill, anchor=anchor)


def tw(d, s, f) -> float:
    return d.textlength(s, font=f)


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def ease_out(x: float) -> float:
    x = clamp01(x)
    return 1 - (1 - x) ** 3


def round_rect(d, box, radius, fill=None, outline=None, width=2):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def chip(d, x, y, s, f, fg, bg):
    w = tw(d, s, f) + 34
    h = f.size + 22
    round_rect(d, [x, y, x + w, y + h], h // 2, fill=bg + (255,))
    text(d, (x + w / 2, y + h / 2 - 2), s, f, fg, anchor="mm", shadow=False)
    return w


def header(d, t, scene_no, total, label="ARank"):
    y = 34
    text(d, (64, y), "ARank", font(F_TITLE, 34), CYAN, shadow=False)
    d.line([(64, y + 48), (64 + 160, y + 48)], fill=CYAN + (255,), width=3)
    text(d, (FRAME_W - 64, y + 4), f"{scene_no:02d} / {total:02d}", font(F_MONO, 26),
         DIM, anchor="ra", shadow=False)
    text(d, (FRAME_W - 64, y + 40), t, font(F_BODY, 24), MUTED, anchor="ra", shadow=False)


def progress_bar(d, frac, color=CYAN):
    y = FRAME_H - 26
    d.line([(64, y), (FRAME_W - 64, y)], fill=(60, 70, 110, 255), width=4)
    x2 = 64 + (FRAME_W - 128) * max(0.0, min(1.0, frac))
    d.line([(64, y), (x2, y)], fill=color + (255,), width=4)


def terminal(d, box, lines_full, reveal, title, live=True, t=0.0):
    x0, y0, x1, y1 = box
    round_rect(d, [x0 + 8, y0 + 12, x1 + 8, y1 + 12], 16, fill=(0, 0, 0, 120))
    round_rect(d, [x0, y0, x1, y1], 16, fill=(9, 12, 26, 246), outline=(52, 62, 100))
    # title bar
    round_rect(d, [x0, y0, x1, y0 + 52], 16, fill=(20, 26, 48, 255))
    d.rectangle([x0, y0 + 34, x1, y0 + 52], fill=(20, 26, 48, 255))
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([x0 + 22 + i * 30, y0 + 18, x0 + 40 + i * 30, y0 + 36], fill=c + (255,))
    text(d, ((x0 + x1) / 2, y0 + 26), title, font(F_BODY, 24), MUTED, anchor="mm", shadow=False)
    if live:
        pulse = 0.5 + 0.5 * math.sin(2 * math.pi * 1.3 * t)
        bx = x1 - 190
        round_rect(d, [bx, y0 + 14, bx + 158, y0 + 40], 13,
                   fill=(30, 20, 24, 255), outline=(220, 70, 70, 200))
        d.ellipse([bx + 14, y0 + 21, bx + 26, y0 + 33], fill=(255, 70, 70, 150 + int(100 * pulse)))
        text(d, (bx + 38, y0 + 27), "LIVE DEMO", font(F_MONO_B, 18), (255, 150, 150), anchor="lm", shadow=False)

    fm = font(F_MONO, 28)
    fm_b = font(F_MONO_B, 28)
    lh = 46
    cx, cy = x0 + 40, y0 + 92
    budget = reveal
    for raw in lines_full:
        kind = raw[0]
        s = raw[1]
        if kind == "cmd":
            used = min(len(s), budget)
            shown = s[:used]
            budget = max(0, budget - len(s))
            text(d, (cx, cy), "$ ", fm_b, GREEN, shadow=False)
            text(d, (cx + tw(d, "$ ", fm_b), cy), shown, fm_b, TEXT, shadow=False)
            if used < len(s):
                d.rectangle([cx + tw(d, "$ ", fm_b) + tw(d, shown, fm_b) + 2, cy + 4,
                             cx + tw(d, "$ ", fm_b) + tw(d, shown, fm_b) + 16, cy + 34], fill=CYAN + (255,))
        elif kind == "out":
            used = min(len(s), budget)
            shown = s[:used]
            budget = max(0, budget - len(s))
            col = TEXT if used == len(s) else MUTED
            text(d, (cx, cy), shown, fm, col, shadow=False)
            if used < len(s):
                d.rectangle([cx + tw(d, shown, fm) + 2, cy + 4, cx + tw(d, shown, fm) + 16, cy + 34],
                            fill=CYAN + (255,))
        elif kind == "ok":
            used = min(len(s), budget)
            shown = s[:used]
            budget = max(0, budget - len(s))
            text(d, (cx, cy), shown, fm_b, GREEN, shadow=False)
            if used < len(s):
                d.rectangle([cx + tw(d, shown, fm_b) + 2, cy + 4, cx + tw(d, shown, fm_b) + 16, cy + 34],
                            fill=CYAN + (255,))
        cy += lh
    if reveal >= sum(len(s) for _, s in lines_full):
        blink = (t * 1.6) % 1.0 < 0.55
        if blink:
            d.rectangle([cx, cy + 4, cx + 16, cy + 34], fill=CYAN + (255,))


# --------------------------------------------------------------------------
# scenes
# --------------------------------------------------------------------------
SCENES = [
    {
        "id": "s1", "type": "title", "label": "Introduction",
        "voice": "This is ARank, a deterministic campaign budget allocation agent built for the HackerRank "
                 "Orchestrate December twenty twenty six challenge. The question it answers: are the campaigns "
                 "working? Across five hundred client requests it decides which ads to fund, where to run them, "
                 "and exactly how much to spend.",
        "data": {
            "title": "ARank",
            "sub": "Deterministic Campaign Budget Allocation Agent",
            "tag": "HackerRank Orchestrate  ·  December 2026  ·  \u201cAre the Campaigns Working?\u201d",
            "chips": ["500 scored requests", "37 / 37 golden", "500 / 500 eval PASS", "0 LLM calls", "$0 cost", "byte-identical"],
        },
    },
    {
        "id": "s2", "type": "flow", "label": "How a decision is made",
        "voice": "Every request flows through the same deterministic path. ARank reads the request and brief, "
                 "detects the client's intent, and resolves evidence and limits exactly as of the decision "
                 "date. It ranks every eligible candidate, spends the budget, and gates the result. No "
                 "language model is ever called, so every rerun is byte identical.",
        "data": {
            "title": "One deterministic path for every request",
            "stages": ["Request", "Intent", "Evidence", "Rank", "Allocate", "Gate", "Plan"],
            "caption": "code/src  \u2014  C1 \u2192 C12  \u00b7  stdlib-first  \u00b7  Decimal money math",
        },
    },
    {
        "id": "s3", "type": "terminal", "label": "Run the scored set",
        "voice": "One command runs all five hundred requests and writes output dot C S V. Every row is then "
                 "validated fail loud: budget reconciliation, eligibility, scope caps, and the as of cutoff.",
        "data": {
            "title": "PowerShell \u2014 ARank scored run",
            "lines": [
                ("cmd", "python code/main.py --offline"),
                ("out", "Wrote 500 rows \u2192 output.csv   sha256: e093daa22d93338c..."),
                ("ok", "[OK] validated: True    llm_calls: 0    C10 validator: PASS"),
            ],
            "typing": 26,
        },
    },
    {
        "id": "s4", "type": "bars", "label": "Rank, then fund",
        "voice": "Inside each decision, ARank ranks the eligible candidates by the client's own metric, like "
                 "cost per outcome, then funds the best ones within the budget while protecting the protected "
                 "secondary limit.",
        "data": {
            "title": "Ranking candidates, then funding the best",
            "metric": "case_37  \u00b7  objective: cost_per_outcome  (lower is better)",
            "rows": [
                ("ad_98  \u00b7  scope_655", "$6.79", 0.95, True),
                ("ad_97  \u00b7  scope_655", "$11.88", 0.58, False),
                ("ad_98  \u00b7  scope_656", "$20.19", 0.30, False),
            ],
            "note": "best candidate funded first  \u00b7  budget $130 reconciled",
        },
    },
    {
        "id": "s5", "type": "sha", "label": "Determinism",
        "voice": "Determinism is enforced, not promised. Running the agent twice produces the identical file, "
                 "byte for byte.",
        "data": {
            "run1": "e093daa22d93338cf142c89e550128e35800b42b07917ded86fe6199d199ca27",
            "run2": "e093daa22d93338cf142c89e550128e35800b42b07917ded86fe6199d199ca27",
        },
    },
    {
        "id": "s6", "type": "terminal", "label": "Golden scorer",
        "voice": "Against the thirty seven sample plans, a strict scorer checks every decision field. "
                 "Allocations, unallocated budget, metrics, comparisons, and creative presence all match "
                 "thirty seven out of thirty seven.",
        "data": {
            "title": "PowerShell \u2014 strict golden scorer",
            "lines": [
                ("cmd", "python -m src.scorer sample_candidate.csv --strict"),
                ("out", "Golden Score (37 cases): alloc=37/37   unalloc=37/37"),
                ("out", "metrics 37/37   comparisons 37/37   creative 37/37"),
                ("ok", "[OK] exit 0 \u2014 every allocation matches the golden plans"),
            ],
            "typing": 30,
        },
    },
    {
        "id": "s7", "type": "terminal", "label": "Independent evaluator",
        "voice": "An independent evaluator, stdlib only and importing nothing from the agent, recomputes "
                 "everything from the raw data. Five hundred pass, zero warnings, zero failures. The full "
                 "suite of twenty six tests also passes.",
        "data": {
            "title": "PowerShell \u2014 independent evaluator (C11)",
            "lines": [
                ("cmd", "python code/evaluation/main.py"),
                ("out", "recomputing from raw SQLite  \u00b7  imports nothing from code/src"),
                ("out", "PASS=500  PASS_WITH_WARNINGS=0  FAIL=0  (of 500)"),
                ("ok", "[OK] 500 / 500 verdicts  \u00b7  pytest 26 passed"),
            ],
            "typing": 26,
        },
    },
    {
        "id": "s8", "type": "output", "label": "A plan you can audit",
        "voice": "Every plan is traceable. Case thirty six funds ad zero nine in scope one three seven nine for "
                 "one hundred twenty five dollars, cites the exact delivery, outcome, and secondary records, and "
                 "explains the decision in a single sentence.",
        "data": {
            "rows": [
                ("allocations_json", "ad_09 @ scope_1379  \u2192  $125"),
                ("primary", "net_value = 447 USD  (projected)"),
                ("secondary", "late_gift_fulfillment_rate = 3.61%  \u2264 6%   meets_limit = true"),
                ("evidence_refs_json", "8 traceable source_ids"),
            ],
            "rationale": "Allocate to ad_09 in scope_1379 ($125); unallocated $0. "
                         "Optimizes net_value under late_gift_fulfillment_rate <= 6%.",
            "head": "output.csv  \u00b7  500 rows  \u00b7  8 columns",
        },
    },
    {
        "id": "s9", "type": "outro", "label": "Closing",
        "voice": "ARank is deterministic, evidence bound, and reproducible. Five hundred campaign plans, zero "
                 "model calls, zero dollars, and a byte identical output on every run.",
        "data": {
            "title": "ARank",
            "sub": "500 plans  \u00b7  0 LLM calls  \u00b7  $0  \u00b7  reproducible",
            "lines": ["python code/main.py --offline", "github.com/Naeem955-something/hackerrank-orchestrate-December"],
        },
    },
]

TOTAL = len(SCENES)


def draw_flow(d, data, lt, sdur, t):
    stages = data["stages"]
    n = len(stages)
    margin, gap = 120, 44
    bw = (FRAME_W - 2 * margin - (n - 1) * gap) // n
    bh, y = 156, 452
    ymid = y + bh / 2
    text(d, (FRAME_W / 2, 250), data["title"], font(F_SEMI, 46), TEXT, anchor="ma")
    centers = [margin + i * (bw + gap) + bw / 2 for i in range(n)]
    pkt = centers[0] + (centers[-1] - centers[0]) * ((lt / 7.0) % 1.0)
    idx = sum(1 for c in centers if pkt >= c) - 1
    for i in range(n - 1):
        x1 = margin + i * (bw + gap) + bw
        x2 = x1 + gap
        col = CYAN if i < idx else (58, 70, 108)
        d.line([(x1, ymid), (x2, ymid)], fill=col + (255,), width=5)
        d.polygon([(x2, ymid), (x2 - 15, ymid - 9), (x2 - 15, ymid + 9)], fill=col + (255,))
    for i, s in enumerate(stages):
        bx = margin + i * (bw + gap)
        lit = i <= idx
        glow = 0.5 + 0.5 * math.sin(2 * math.pi * 0.6 * t - i * 0.5)
        round_rect(d, [bx, y, bx + bw, y + bh], 20,
                   fill=(16, 26, 46, 255) if lit else (12, 16, 32, 255),
                   outline=(CYAN if lit else (48, 58, 92)) + (255,), width=3)
        if lit:
            round_rect(d, [bx, y, bx + bw, y + bh], 20, outline=CYAN + (int(110 * glow),), width=6)
        text(d, (bx + bw / 2, y + 40), f"{i + 1:02d}", font(F_MONO_B, 26),
             CYAN if lit else DIM, anchor="ma", shadow=False)
        text(d, (bx + bw / 2, y + 92), s, font(F_SEMI, 34), TEXT if lit else DIM, anchor="ma")
    for r, a in [(28, 55), (19, 120), (11, 220)]:
        d.ellipse([pkt - r, ymid - r, pkt + r, ymid + r], fill=CYAN + (a,))
    text(d, (FRAME_W / 2, y + bh + 96), data["caption"], font(F_MONO, 28), MUTED, anchor="ma")


def draw_bars(d, data, lt, sdur, t):
    text(d, (FRAME_W / 2, 214), data["title"], font(F_SEMI, 46), TEXT, anchor="ma")
    text(d, (FRAME_W / 2, 278), data["metric"], font(F_MONO, 27), MUTED, anchor="ma", shadow=False)
    x0, x1 = 150, FRAME_W - 160
    maxw = x1 - x0
    y, rowh = 400, 112
    for i, (label, val, frac, hi) in enumerate(data["rows"]):
        grow = ease_out(clamp01((lt - 0.4 - i * 0.35) / 0.9))
        barw = maxw * frac * grow
        col = GREEN if hi else VIOLET
        text(d, (x0, y), label, font(F_SEMI, 32), TEXT if hi else MUTED, shadow=False)
        text(d, (x1, y), val, font(F_MONO_B, 32), GREEN if hi else TEXT, anchor="ra", shadow=False)
        round_rect(d, [x0, y + 48, x1, y + 92], 22, fill=(18, 24, 44, 255), outline=(50, 60, 96))
        if barw > 4:
            round_rect(d, [x0, y + 48, x0 + barw, y + 92], 22, fill=col + (235,))
        if hi:
            pulse = 0.5 + 0.5 * math.sin(2 * math.pi * 1.4 * t)
            round_rect(d, [x0 - 4, y + 44, x0 + barw + 4, y + 96], 24,
                       outline=GREEN + (150 + int(90 * pulse),), width=4)
        y += rowh
    text(d, (FRAME_W / 2, y + 26), data["note"], font(F_BODY, 30), MUTED, anchor="ma", shadow=False)


def render_scene(frame, d, scene, lt, sdur, t_global):
    kind = scene["type"]
    data = scene["data"]
    fade = min(1.0, lt / 0.6) * min(1.0, (sdur - lt) / 0.5)

    if kind == "title":
        cx = FRAME_W / 2
        y = 300 + (1 - fade) * 20
        text(d, (cx, y), data["title"], font(F_TITLE, 168), CYAN, anchor="ma")
        text(d, (cx, y + 210), data["sub"], font(F_SEMI, 52), TEXT, anchor="ma")
        text(d, (cx, y + 292), data["tag"], font(F_BODY, 30), MUTED, anchor="ma")
        d.line([(cx - 420, y + 360), (cx + 420, y + 360)], fill=VIOLET + (200,), width=3)
        x = cx - 660
        for c in data["chips"]:
            w = chip(d, x, y + 410, c, font(F_SEMI, 26), CYAN, (18, 30, 46))
            x += w + 18

    elif kind == "flow":
        draw_flow(d, data, lt, sdur, t_global)

    elif kind == "bars":
        draw_bars(d, data, lt, sdur, t_global)

    elif kind == "terminal":
        lines = data["lines"]
        nchars = sum(len(s) for _, s in lines)
        reveal = int(data["typing"] * max(0.0, lt - 0.35))
        terminal(d, (150, 250, FRAME_W - 150, 880), lines, min(reveal, nchars), data["title"], t=t_global)

    elif kind == "sha":
        text(d, (FRAME_W / 2, 190), "Byte-identical across runs", font(F_SEMI, 48), TEXT, anchor="ma")
        box = (230, 300, FRAME_W - 230, 800)
        round_rect(d, [box[0], box[1], box[2], box[3]], 20, fill=(10, 14, 28, 246), outline=(52, 62, 100))
        fm = font(F_MONO, 30)
        fmb = font(F_MONO_B, 30)
        text(d, (box[0] + 40, box[1] + 40), "run 1   sha256", font(F_BODY, 28), MUTED, shadow=False)
        text(d, (box[0] + 40, box[1] + 82), data["run1"], fm, CYAN, shadow=False)
        text(d, (box[0] + 40, box[1] + 190), "run 2   sha256", font(F_BODY, 28), MUTED, shadow=False)
        text(d, (box[0] + 40, box[1] + 232), data["run2"], fm, VIOLET, shadow=False)
        # verdict badge
        pulse = 0.5 + 0.5 * math.sin(2 * math.pi * 1.1 * t_global)
        bx, by = box[0] + 40, box[1] + 340
        round_rect(d, [bx, by, bx + 500, by + 76], 38, fill=(12, 40, 34, 255),
                   outline=GREEN + (150 + int(80 * pulse),))
        text(d, (bx + 250, by + 38), "IDENTICAL  =  True", font(F_MONO_B, 34), GREEN, anchor="mm", shadow=False)

    elif kind == "output":
        text(d, (FRAME_W / 2, 150), "A plan you can audit  \u2014  case_36", font(F_SEMI, 48), TEXT, anchor="ma")
        text(d, (FRAME_W / 2, 214), data["head"], font(F_MONO, 26), MUTED, anchor="ma", shadow=False)
        bx0, by0, bx1, by1 = 170, 280, FRAME_W - 170, 820
        round_rect(d, [bx0, by0, bx1, by1], 20, fill=(10, 14, 28, 244), outline=(52, 62, 100))
        fk = font(F_MONO, 28)
        fv = font(F_MONO_B, 28)
        y = by0 + 46
        for k, v in data["rows"]:
            text(d, (bx0 + 44, y), k, fk, VIOLET, shadow=False)
            text(d, (bx0 + 520, y), v, fv, TEXT, shadow=False)
            y += 62
        y += 6
        d.line([(bx0 + 44, y), (bx1 - 44, y)], fill=(52, 62, 100, 255), width=2)
        y += 26
        text(d, (bx0 + 44, y), "rationale", fk, AMBER, shadow=False)
        fr = font(F_BODY, 28)
        words = data["rationale"].split()
        line, ly = "", y + 48
        for w_ in words:
            if tw(d, line + " " + w_, fr) > (bx1 - bx0 - 96):
                text(d, (bx0 + 44, ly), line, fr, TEXT, shadow=False)
                ly += 40
                line = w_
            else:
                line = (line + " " + w_).strip()
        text(d, (bx0 + 44, ly), line, fr, TEXT, shadow=False)

    elif kind == "outro":
        cx = FRAME_W / 2
        text(d, (cx, 360), data["title"], font(F_TITLE, 150), CYAN, anchor="ma")
        text(d, (cx, 540), data["sub"], font(F_SEMI, 46), TEXT, anchor="ma")
        d.line([(cx - 380, 620), (cx + 380, 620)], fill=VIOLET + (200,), width=3)
        y = 680
        for ln in data["lines"]:
            text(d, (cx, y), ln, font(F_MONO, 30), MUTED, anchor="ma", shadow=False)
            y += 52

    header(d, scene["label"], SCENES.index(scene) + 1, TOTAL)
    progress_bar(d, (SCENES.index(scene) + fade) / TOTAL)


# --------------------------------------------------------------------------
# audio
# --------------------------------------------------------------------------
async def synth_one(text: str, out_mp3: Path):
    comm = edge_tts.Communicate(text, VOICE, rate=RATE)
    await comm.save(str(out_mp3))


def mp3_to_wav(mp3: Path, wav: Path):
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(mp3),
                    "-ar", "44100", "-ac", "1", str(wav)], check=True)


def read_wav(path: Path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes(), w.getframerate(), w.readframes(w.getnframes())


def build_audio() -> list[float]:
    VOICE_DIR.mkdir(exist_ok=True)
    durations: list[float] = []
    for sc in SCENES:
        mp3 = VOICE_DIR / f"{sc['id']}.mp3"
        wav = VOICE_DIR / f"{sc['id']}.wav"
        asyncio.run(synth_one(sc["voice"], mp3))
        mp3_to_wav(mp3, wav)
        n, sr, _ = read_wav(wav)
        dur = n / sr
        durations.append(dur + TAIL_PAD)
        print(f"  voice {sc['id']}: {dur:6.2f}s  (+{TAIL_PAD}s pad)")

    # assemble master wav
    master = VOICE_DIR / "master.wav"
    sr = 44100
    with wave.open(str(master), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sr)
        out.writeframes(b"\x00\x00" * int(sr * LEAD_IN))
        for sc, dur in zip(SCENES, durations):
            _, _, frames = read_wav(VOICE_DIR / f"{sc['id']}.wav")
            out.writeframes(frames)
            pad = dur - (len(frames) // 2) / sr
            out.writeframes(b"\x00\x00" * int(sr * max(0.0, pad)))
    return durations


# --------------------------------------------------------------------------
# render
# --------------------------------------------------------------------------
def main():
    print("Synthesising narration ...")
    durations = build_audio()

    starts = []
    acc = LEAD_IN
    for d in durations:
        starts.append(acc)
        acc += d
    total_dur = acc
    total_frames = int(total_dur * FPS)
    print(f"Total duration {total_dur:.2f}s  ->  {total_frames} frames @ {FPS}fps")

    base = build_base()
    scan = build_scanlines()
    out_mp4 = ROOT / "arank_showcase.mp4"

    cmd = [FFMPEG, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{FRAME_W}x{FRAME_H}", "-r", str(FPS), "-i", "-",
           "-i", str(VOICE_DIR / "master.wav"),
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out_mp4)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    print("Rendering frames ...")
    for i in range(total_frames):
        t = i / FPS
        si = 0
        for k in range(len(SCENES)):
            if t >= starts[k]:
                si = k
        lt = t - starts[si]
        sdur = durations[si]

        fx = fx_layer(t)
        frame = Image.alpha_composite(base, fx)
        d = ImageDraw.Draw(frame)
        draw_particles(d, t)
        render_scene(frame, d, SCENES[si], lt, sdur, t)
        frame.alpha_composite(scan)
        fade = min(1.0, lt / 0.45) * min(1.0, (sdur - lt) / 0.4)
        if fade < 1.0:
            frame.alpha_composite(Image.new("RGBA", (FRAME_W, FRAME_H), (0, 0, 0, int((1 - fade) * 235))))
        proc.stdin.write(frame.convert("RGB").tobytes())
        if i % 300 == 0:
            print(f"  frame {i}/{total_frames}  ({100*i//total_frames}%)")

    proc.stdin.close()
    proc.wait()
    print(f"Wrote {out_mp4}  ({out_mp4.stat().st_size/1e6:.2f} MB)")

    # small, web-safe copy for the GitHub drag-and-drop upload (< 10 MB)
    web = ROOT / "arank_showcase_web.mp4"
    for scale, crf in [("1920:-2", "28"), ("1600:-2", "27"), ("1280:-2", "26"), ("1280:-2", "28")]:
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(out_mp4),
                        "-vf", f"scale={scale}:flags=lanczos",
                        "-c:v", "libx264", "-preset", "slow", "-crf", crf, "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-movflags", "+faststart", str(web)],
                       check=True)
        mb = web.stat().st_size / 1e6
        print(f"  web copy scale={scale} crf={crf}: {mb:.2f} MB")
        if mb < 9.5:
            break


if __name__ == "__main__":
    main()
