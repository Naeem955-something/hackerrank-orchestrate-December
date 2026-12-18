"""Build an auto-playing GIF preview (montage of highlight moments) from the MP4."""

from __future__ import annotations

import subprocess
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
SRC = ROOT / "arank_showcase.mp4"
OUT = ROOT / "arank_showcase_preview.gif"
TMP = ROOT / "gif_tmp.mp4"

# (start_seconds, duration) highlight windows from the real timeline
CLIPS = [
    (5.0, 3.0),     # s1 title
    (58.5, 3.0),    # s3 scored run terminal
    (105.0, 3.0),   # s5 golden scorer
    (131.0, 3.0),   # s7 independent evaluator
    (150.0, 3.0),   # s8 auditable plan
    (176.0, 3.0),   # s9 outro
]
W = 880
FPS = 11


def main():
    # 1) build a downscaled montage mp4
    parts = []
    filt = []
    for i, (s, d) in enumerate(CLIPS):
        filt.append(f"[0:v]trim=start={s}:duration={d},setpts=PTS-STARTPTS[v{i}]")
    filt.append("".join(f"[v{i}]" for i in range(len(CLIPS))) + f"concat=n={len(CLIPS)}:v=1:a=0[cat]")
    filt.append(f"[cat]scale={W}:-2:flags=lanczos,fps={FPS}[scaled]")
    fc = ";".join(filt)
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(SRC),
                    "-filter_complex", fc, "-map", "[scaled]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(TMP)], check=True)

    # 2) palette-based GIF
    pal = ROOT / "gif_palette.png"
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(TMP),
                    "-vf", f"fps={FPS},palettegen=max_colors=128", str(pal)], check=True)
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(TMP), "-i", str(pal),
                    "-lavfi", f"fps={FPS}[x];[x][1:v]paletteuse=dither=sierra2_4a",
                    "-loop", "0", str(OUT)], check=True)
    print(f"Wrote {OUT}  ({OUT.stat().st_size/1e6:.2f} MB)")


if __name__ == "__main__":
    main()
