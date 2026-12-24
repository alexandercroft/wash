"""WASH. core: strips metadata (including C2PA) and makes altered copies of photos and videos.

Levels:
  1 - metadata only. Video is not re-encoded, photo pixels are not touched.
      Orientation and the ICC colour profile stay: without them a photo turns
      sideways or changes colour.
  2 - plus small edits: zoom, perspective, colour, speed, noise, equalizer,
      a faint grid and texture over the picture.
  3 - the same but stronger, plus rotation, darker edges, a slow smooth zoom,
      audio pitch, optional mirror.

Every copy gets its own random set of edits. Every result is checked with
c2patool and exiftool.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

VIDEO_EXT = {".mp4", ".mov", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}

# exiftool groups that say who made the file, with what, when and where.
_META_GROUPS = ("EXIF", "IFD", "XMP", "IPTC", "JUMBF", "GPS", "Keys", "ItemList",
                "UserData", "Photoshop", "MakerNotes", "Apple")
_ALLOWED_TAGS = {
    "Encoder", "HandlerType", "HandlerVendorID",  # ffmpeg's own signature
    # needed to show the photo upright; exiftool adds the rest to keep EXIF valid
    "Orientation", "XResolution", "YResolution", "ResolutionUnit", "YCbCrPositioning",
}
# PNG header fields. Everything else in the PNG group is text somebody wrote there.
_PNG_HEADER = {"ImageWidth", "ImageHeight", "BitDepth", "ColorType", "Compression", "Filter",
               "Interlace", "SRGBRendering", "Gamma", "WhitePointX", "WhitePointY", "RedX", "RedY",
               "GreenX", "GreenY", "BlueX", "BlueY", "Palette", "Transparency", "BackgroundColor",
               "SignificantBits", "ProfileName", "AnimationFrames", "AnimationPlays"}
# iPhone HEIC: how to read the depth map and the HDR layer stored in the same file
_HEIC_LAYERS = ("XMP-HDRGainMap", "XMP-apdi", "XMP-depth", "XMP-portrait", "XMP-semanticSegmentation")
_ENCODER_MARKS = (b"x264 - core", b"x265 (build")
TOOLS = ("ffmpeg", "ffprobe", "exiftool", "c2patool")


@dataclass
class Result:
    src: str
    out: str
    level: int
    c2pa_before: bool
    c2pa_after: bool
    leftover: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.c2pa_after and not self.leftover

    def as_dict(self) -> dict:
        return {"src": self.src, "out": self.out, "level": self.level,
                "c2pa_before": self.c2pa_before, "c2pa_after": self.c2pa_after,
                "leftover": self.leftover, "params": self.params, "ok": self.ok}


# ---------- helpers ----------

_children: set[subprocess.Popen] = set()
_tmpdirs: set[str] = set()
_closing = False


@atexit.register
def _stop() -> None:
    """The window was closed during work: stop ffmpeg and leave no temporary files."""
    global _closing
    _closing = True
    for p in list(_children):
        p.kill()
    for d in list(_tmpdirs):
        shutil.rmtree(d, ignore_errors=True)


def missing_tools() -> list[str]:
    return [t for t in TOOLS if not shutil.which(t)]


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    if _closing:
        raise RuntimeError("WASH is closing")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _children.add(p)
    try:
        out, err = p.communicate()
    finally:
        _children.discard(p)
    if p.returncode != 0:
        tail = (err or out).strip().splitlines()[-3:]
        raise RuntimeError(f"{os.path.basename(cmd[0])}: " + " | ".join(tail))
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def kind_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    raise ValueError(f"Unsupported format: {ext or 'no extension'}")


def has_c2pa(path: str) -> bool:
    """True if c2patool sees a manifest OR a JUMBF block is still in the file."""
    p = subprocess.run(["c2patool", path], capture_output=True, text=True)
    if p.returncode == 0 and '"manifests"' in p.stdout:
        return True
    out = subprocess.run(["exiftool", "-JUMBF:all", "-s", path], capture_output=True, text=True)
    return bool(out.stdout.strip())


def leftover_meta(path: str) -> list[str]:
    """Tags that still say something about the origin (empty = clean)."""
    p = subprocess.run(["exiftool", "-j", "-a", "-G1", "-s", "-all", "-Trailer", path], capture_output=True, text=True)
    try:
        data = json.loads(p.stdout)[0]
    except Exception:
        raise RuntimeError("exiftool could not read the file") from None
    if data.get("ExifTool:Error"):
        raise RuntimeError(f"Broken file: {data['ExifTool:Error']}")
    is_video = os.path.splitext(path)[1].lower() in VIDEO_EXT
    left = []
    if is_video and (_has_signature(path) or _encoder_mark(path)):
        left.append("Video:encoder signature inside the stream")
    is_heic = os.path.splitext(path)[1].lower() in (".heic", ".heif")
    for key, val in data.items():
        if ":" not in key:
            continue
        group, tag = key.split(":", 1)
        if tag in _ALLOWED_TAGS or str(val).startswith("Lavf"):  # ffmpeg itself
            continue
        if is_heic and (tag == "XMPToolkit" or group.startswith(_HEIC_LAYERS)):
            continue
        if (any(group.startswith(g) for g in _META_GROUPS)
                or (group == "PNG" and tag not in _PNG_HEADER)
                or (group == "File" and tag in ("Comment", "Trailer"))
                or (is_video and tag.endswith("Date") and group != "System" and not str(val).startswith("0000"))):
            left.append(f"{group}:{tag}={str(val)[:60]}")
    return left


def probe(path: str) -> dict:
    p = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", path])
    streams = json.loads(p.stdout).get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None:
        raise RuntimeError("No video or image in the file")
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(round(float(sd["rotation"]))) % 360
    if rot in (90, 270):  # ffmpeg rotates the frame itself, so the sides swap
        w, h = h, w
    num, den = (v.get("avg_frame_rate") or "0/0").split("/")
    return {"w": w, "h": h, "fps": float(num) / float(den) if float(num) and float(den) else 30.0, "vcodec": v.get("codec_name"),
            "subs": [x for s in streams if s.get("codec_name") == "mov_text" for x in ("-map", f"0:{s['index']}")],
            "audio": a is not None, "sr": int(a.get("sample_rate", 48000)) if a else 48000}


def _check_readable(path: str) -> None:
    """A half-downloaded or fake file must be an error, not a clean result."""
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXT | {".heic", ".heif"}:
        boxes = list(_top_boxes(path))
        if not boxes or boxes[-1][1] > os.path.getsize(path):
            raise RuntimeError("Broken file: it is incomplete or not what its extension says")
    if ext in VIDEO_EXT:
        probe(path)
    elif ext in (".heic", ".heif"):
        if "<nil>" in _run(["sips", "-g", "pixelWidth", path]).stdout:
            raise RuntimeError("Broken file: the picture cannot be read")
    else:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None  # 200-megapixel phone photos are fine
        try:
            with Image.open(path) as im:
                im.load()
        except Exception as e:
            raise RuntimeError(f"Broken file: {e.__class__.__name__}") from None


def _unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{stem}-{i}{ext}"):
        i += 1
    return f"{stem}-{i}{ext}"


def _encoder_mark(path: str) -> bool:
    """x264 and x265 write their name and settings into the first frame."""
    for start, _, typ in _top_boxes(path):
        if typ == b"mdat":
            with open(path, "rb") as f:
                f.seek(start)
                return any(m in f.read(4 * 1024 * 1024) for m in _ENCODER_MARKS)
    return False


def _sei_bsf(vcodec: str | None) -> list[str]:
    """Drop SEI units, where encoders write their signature."""
    if vcodec == "h264":
        return ["-bsf:v", "filter_units=remove_types=6"]
    if vcodec == "hevc":
        return ["-bsf:v", "filter_units=remove_types=39|40"]
    return []


# ---------- encoder signature in the HEVC header ----------
# x265 puts it into hvcC, while filter_units only cleans packets.

def _boxes(buf, start: int, end: int):
    while start + 8 <= end:
        size = int.from_bytes(buf[start:start + 4], "big") or end - start
        if size < 8 or start + size > end:
            return
        yield start, start + size, bytes(buf[start + 4:start + 8])
        start += size


def _top_boxes(path: str):
    """Top-level parts of an MP4, MOV or HEIC file: (start, end, type)."""
    with open(path, "rb") as f:
        pos, total = 0, os.path.getsize(path)
        while pos + 8 <= total:
            f.seek(pos)
            head = f.read(16)
            size = int.from_bytes(head[:4], "big")
            if size == 1:
                size = int.from_bytes(head[8:16], "big")
            size = size or total - pos
            if size < 8:
                return
            yield pos, pos + size, head[4:8]
            pos += size


def _read_moov(path: str) -> tuple[int, bytearray]:
    for start, end, typ in _top_boxes(path):
        if typ == b"moov":
            with open(path, "rb") as f:
                f.seek(start)
                return start, bytearray(f.read(end - start))
    return 0, bytearray()


def _find_hvcc(buf, start: int, end: int):
    for a, b, typ in _boxes(buf, start, end):
        if typ in (b"trak", b"mdia", b"minf", b"stbl"):
            yield from _find_hvcc(buf, a + 8, b)
        elif typ == b"stsd":
            for c, d, _ in _boxes(buf, a + 16, b):
                for e, f, child in _boxes(buf, c + 86, d):  # 86 = video sample entry header
                    if child == b"hvcC":
                        yield e, f


def _without_signature(box: bytes) -> bytes:
    """hvcC without SEI user_data_unregistered. Other SEI (HDR, alpha) stay."""
    body, arrays, pos = box[8:], [], 23
    for _ in range(body[22]):
        head, count = body[pos], int.from_bytes(body[pos + 1:pos + 3], "big")
        pos += 3
        nals = []
        for _ in range(count):
            size = int.from_bytes(body[pos:pos + 2], "big")
            nal = body[pos + 2:pos + 2 + size]
            if not (head & 63 in (39, 40) and size > 2 and nal[2] == 5):
                nals.append(body[pos:pos + 2 + size])
            pos += 2 + size
        if nals:
            arrays.append(bytes([head]) + len(nals).to_bytes(2, "big") + b"".join(nals))
    new = body[:22] + bytes([len(arrays)]) + b"".join(arrays) + body[pos:]
    return (len(new) + 8).to_bytes(4, "big") + b"hvcC" + new


def _has_signature(path: str) -> bool:
    _, moov = _read_moov(path)
    return any(len(_without_signature(bytes(moov[a:b]))) < b - a
               for a, b in _find_hvcc(moov, 8, len(moov)))


def _strip_signature(path: str) -> None:
    offset, moov = _read_moov(path)
    changed = False
    for a, b in list(_find_hvcc(moov, 8, len(moov))):
        new = _without_signature(bytes(moov[a:b]))
        gap = b - a - len(new)
        if gap:  # pad with an empty "free" box so frame offsets do not move
            moov[a:b] = new + gap.to_bytes(4, "big") + b"free" + bytes(gap - 8)
            changed = True
    if changed:
        with open(path, "r+b") as f:
            f.seek(offset)
            f.write(moov)


# ---------- level 1: metadata only ----------

def _strip_video(src: str, dst: str) -> None:
    info = probe(src)
    # SEI also carries captions and HDR10+, so it goes only when a signature is there
    sei = _sei_bsf(info["vcodec"]) if _encoder_mark(src) else []
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", src,
           "-map", "0:v:0", "-map", "0:a?", *info["subs"],
           "-c", "copy", *sei,
           "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
           "-movflags", "+faststart", dst]
    _run(cmd)
    if info["vcodec"] == "hevc":
        _strip_signature(dst)


def _write_still(cmd: list[str], dst: str) -> None:
    """Write a still from ffmpeg. WebP goes through Pillow: Homebrew ffmpeg has no encoder."""
    if not dst.lower().endswith(".webp"):
        _run([*cmd, dst])
        return
    from PIL import Image
    png = dst + ".png"
    _run([*cmd, png])
    with Image.open(png) as im:
        im.save(dst, "WEBP", quality=95)
    os.remove(png)


def _wipe_image(path: str, profile_from: str, orientation: bool) -> None:
    """Remove every tag, then put back what the picture needs to look right."""
    keep = ["-ICC_Profile"] + (["-Orientation"] if orientation else [])
    _run(["exiftool", "-q", "-overwrite_original", "-all=",
          "-tagsfromfile", profile_from, *keep, path])


def _strip_image(src: str, dst: str) -> None:
    shutil.copyfile(src, dst)
    _wipe_image(dst, src, orientation=True)


# ---------- levels 2-3: image edits ----------

def _upright(src: str, dst: str) -> None:
    """Turn the pixels the way Orientation says. Refuse what the edits would ruin."""
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        if getattr(im, "is_animated", False):
            raise RuntimeError("Animated image: only level 1 is supported")
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            raise RuntimeError("Image with transparency: only level 1 is supported")
        if im.mode not in ("RGB", "L"):
            raise RuntimeError(f"Colour mode {im.mode}: only level 1 is supported")
        ImageOps.exif_transpose(im).convert("RGB").save(dst, "PNG", compress_level=1)


def _away_from_one(rng: random.Random, lo: float, hi: float, dead: float) -> float:
    """Random number in [lo, hi], at least `dead` away from 1.0."""
    while True:
        x = rng.uniform(lo, hi)
        if abs(x - 1.0) >= dead:
            return x


def make_params(level: int, rng: random.Random, mirror: bool) -> dict:
    strong = level >= 3
    skew = (0.035, 0.006) if strong else (0.015, 0.003)  # little along y, or lines of text tilt
    return {
        "zoom": round(rng.uniform(1.05, 1.08) if strong else rng.uniform(1.015, 1.03), 4),
        "fx": round(rng.uniform(0.15, 0.85), 3),       # where to shift the frame along X
        "fy": round(rng.uniform(0.15, 0.85), 3),
        "angle": round(rng.uniform(0.3, 0.6) * rng.choice((-1, 1)), 3) if strong else 0.0,
        "skew": [round(rng.uniform(0, skew[i % 2]), 4) for i in range(8)],  # how far each corner moves in, x and y
        "drift": 0.012 if strong else 0.0,             # slow zoom there and back
        "hue": round(rng.uniform(2, 4) * rng.choice((-1, 1)) if strong else rng.uniform(1, 2) * rng.choice((-1, 1)), 2),
        "texture": rng.randint(4, 6) if strong else rng.randint(2, 3),  # brightness steps of 255
        "cells": rng.randint(6, 11),                   # texture spots across the frame
        "grid": 2 if strong else 1,
        "grid_step": round(rng.uniform(0.035, 0.07), 4),
        "edges": rng.randint(6, 12) if strong else 0,
        "eq": [round(rng.uniform(1, 2) * rng.choice((-1, 1)) * (1 if strong else 0.5), 2) for _ in range(3)],
        "brightness": round(rng.uniform(-0.03, 0.03) if strong else rng.uniform(-0.015, 0.015), 4),
        "contrast": round(_away_from_one(rng, 0.95, 1.05, 0.01) if strong else _away_from_one(rng, 0.97, 1.03, 0.005), 4),
        "saturation": round(_away_from_one(rng, 0.92, 1.08, 0.015) if strong else _away_from_one(rng, 0.95, 1.05, 0.01), 4),
        "gamma": round(rng.uniform(0.97, 1.03) if strong else rng.uniform(0.985, 1.015), 4),
        "noise": rng.randint(4, 7) if strong else rng.randint(2, 4),
        "speed": round(_away_from_one(rng, 0.97, 1.03, 0.01) if strong else _away_from_one(rng, 0.98, 1.02, 0.008), 4),
        "pitch": round(_away_from_one(rng, 0.97, 1.03, 0.01), 4) if strong else 1.0,
        "mirror": bool(mirror and strong),
        "seed": rng.randint(0, 2**31 - 1),
    }


def _corners(p: dict, w: int, h: int, fps: float) -> str:
    """Zoom, rotation and perspective in one step: which four points of the frame become its corners."""
    a = math.radians(p["angle"])
    pts = []
    for i, (sx, sy) in enumerate(((-1, -1), (1, -1), (-1, 1), (1, 1))):
        x = sx * w / 2 * (1 - 2 * p["skew"][2 * i]) / p["zoom"]
        y = sy * h / 2 * (1 - 2 * p["skew"][2 * i + 1]) / p["zoom"]
        pts.append((x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)))
    # never look outside the frame: that would show smeared edges
    k = min(1, *(w / 2 / abs(x) for x, _ in pts), *(h / 2 / abs(y) for _, y in pts))
    pts = [(x * k, y * k) for x, y in pts]
    lo_x, hi_x = -w / 2 - min(x for x, _ in pts), w / 2 - max(x for x, _ in pts)
    lo_y, hi_y = -h / 2 - min(y for _, y in pts), h / 2 - max(y for _, y in pts)
    cx = w / 2 + lo_x + (hi_x - lo_x) * p["fx"]
    cy = h / 2 + lo_y + (hi_y - lo_y) * p["fy"]
    move = f"*(1-{p['drift'] / 2}*(1-cos(2*PI*on/{fps * 14:.1f})))" if fps and p["drift"] else ""
    parts = []
    for i, (x, y) in enumerate(pts):
        parts += [f"x{i}='{cx:.3f}+({x:.3f}){move}'", f"y{i}='{cy:.3f}+({y:.3f}){move}'"]
    return "perspective=" + ":".join(parts) + ":interpolation=cubic" + (":eval=frame" if move else "")


def _veil(p: dict, w: int, h: int, chroma: int, dst: str) -> None:
    """One raw YUV frame that is added to the picture: 128 changes nothing."""
    from PIL import Image, ImageChops, ImageDraw
    rng = random.Random(p["seed"])
    rows = max(2, round(p["cells"] * h / w))
    spots = bytes(128 + rng.randint(-p["texture"], p["texture"]) for _ in range(p["cells"] * rows))
    veil = Image.frombytes("L", (p["cells"], rows), spots).resize((w, h), Image.Resampling.BICUBIC)
    lines = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(lines)
    step = max(8, round(min(w, h) * p["grid_step"]))
    for x in range(rng.randrange(step), w, step):
        draw.line((x, 0, x, h), fill=p["grid"])
    for y in range(rng.randrange(step), h, step):
        draw.line((0, y, w, y), fill=p["grid"])
    veil = ImageChops.add(veil, lines)
    if p["edges"]:
        dark = Image.radial_gradient("L").point([max(0, i - 110) * p["edges"] // 145 for i in range(256)])
        veil = ImageChops.subtract(veil, dark.resize((w, h), Image.Resampling.BICUBIC))
    with open(dst, "wb") as f:
        f.write(veil.tobytes())
        f.write(b"\x80" * (2 * chroma))


def _graph(p: dict, w: int, h: int, fps: float, fmt: str) -> str:
    """Input 0 is the picture, input 1 is the veil. fps is 0 for photos."""
    parts = [f"format={fmt}"] + (["hflip"] if p["mirror"] else [])
    parts += [_corners(p, w, h, fps),
              f"eq=brightness={p['brightness']}:contrast={p['contrast']}"
              f":saturation={p['saturation']}:gamma={p['gamma']}",
              f"hue=h={p['hue']}"]
    grain = f"noise=alls={p['noise']}:allf={'t+u' if fps else 'u'}:all_seed={p['seed'] % 100000}"
    end = f",setpts=PTS/{p['speed']}" if fps else ""
    return (f"[0:v:0]{','.join(parts)}[a];[a][1:v]blend=all_mode=grainmerge:eof_action=repeat,"
            f"{grain}{end},format={fmt}[out]")


def _af(p: dict, sr: int) -> str:
    parts = ["aresample=async=1:first_pts=0"]  # sound that starts later than the picture stays in place
    if p["pitch"] != 1.0:  # change pitch, keep duration
        parts += [f"asetrate={round(sr * p['pitch'])}", f"aresample={sr}", f"atempo={1 / p['pitch']:.5f}"]
    parts.append(f"atempo={p['speed']}")
    parts += [f"equalizer=f={f}:t=o:w=1.5:g={g}" for f, g in zip((180, 1200, 5000), p["eq"])]
    return ",".join(parts)


def _remix_video(src: str, dst: str, p: dict) -> None:
    info = probe(src)
    w, h = info["w"], info["h"]
    veil = dst + ".yuv"
    _veil(p, w, h, ((w + 1) // 2) * ((h + 1) // 2), veil)
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", src,
           "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-i", veil,
           "-filter_complex", _graph(p, w, h, info["fps"], "yuv420p"), "-map", "[out]", "-map", "0:a:0?",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high",
           *_sei_bsf("h264")]
    if info["audio"]:
        cmd += ["-af", _af(p, info["sr"]), "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", dst]
    _run(cmd)


def _remix_image(src: str, dst: str, p: dict) -> None:
    upright = dst + ".upright.png"
    _upright(src, upright)
    info = probe(upright)
    ext = os.path.splitext(dst)[1].lower()
    q = {".jpg": ["-q:v", "2"], ".jpeg": ["-q:v", "2"]}.get(ext, [])
    w, h = info["w"], info["h"]
    veil = dst + ".yuv"
    _veil(p, w, h, w * h, veil)
    _write_still(["ffmpeg", "-v", "error", "-y", "-i", upright,
                  "-f", "rawvideo", "-pix_fmt", "yuv444p", "-s", f"{w}x{h}", "-i", veil,
                  "-filter_complex", _graph(p, w, h, 0, "yuv444p"), "-map", "[out]", "-frames:v", "1",
                  "-map_metadata", "-1", *q], dst)
    _wipe_image(dst, src, orientation=False)


# ---------- entry point ----------

def process(src: str, level: int, out_dir: str, copies: int = 1,
            mirror: bool = False, seed: int | None = None) -> list[Result]:
    if level not in (1, 2, 3):
        raise ValueError("Level must be 1, 2 or 3")
    kind = kind_of(src)
    if missing_tools():
        raise RuntimeError(f"Missing: {', '.join(missing_tools())}. Run: brew install ffmpeg exiftool c2patool")
    _check_readable(src)
    os.makedirs(out_dir, exist_ok=True)
    copies = 1 if level == 1 else max(1, min(int(copies), 20))
    rng = random.Random(seed)
    c2pa_before = has_c2pa(src)

    stem, ext = os.path.splitext(os.path.basename(src))
    ext = ext.lower()
    tmpdir = tempfile.mkdtemp(prefix="wash_")
    _tmpdirs.add(tmpdir)
    try:
        # neutral names inside: ffmpeg and exiftool read "%" in a file name as a template
        link = os.path.join(tmpdir, "src" + ext)
        os.symlink(os.path.abspath(src), link)
        work_src = link
        if kind == "image" and ext in (".heic", ".heif") and level > 1:
            work_src = os.path.join(tmpdir, "heic.jpg")  # neither Pillow nor ffmpeg reads HEIC well
            _run(["sips", "-s", "format", "jpeg", link, "-s", "formatOptions", "best", "--out", work_src])
            ext = ".jpg"

        results = []
        for i in range(copies):
            suffix = f"_L{level}" + (f"_{i + 1:02d}" if copies > 1 else "")
            tmp_out = os.path.join(tmpdir, f"out{suffix}{ext}")
            params = {}
            if level == 1:
                (_strip_video if kind == "video" else _strip_image)(work_src, tmp_out)
            else:
                params = make_params(level, rng, mirror)
                (_remix_video if kind == "video" else _remix_image)(work_src, tmp_out, params)
            results.append(Result(src=src, out=tmp_out, level=level, c2pa_before=c2pa_before,
                                  c2pa_after=has_c2pa(tmp_out), leftover=leftover_meta(tmp_out),
                                  params=params))
        for res in results:  # only finished files reach the output folder
            final = _unique_path(os.path.join(out_dir, stem + os.path.basename(res.out)[len("out"):]))
            part = os.path.join(out_dir, f".{os.path.basename(final)}.part")
            try:
                shutil.move(res.out, part)
                os.replace(part, final)
            except BaseException:
                if os.path.exists(part):
                    os.remove(part)
                raise
            res.out = final
        return results
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _tmpdirs.discard(tmpdir)


def check(path: str) -> dict:
    """Report without changes: is there C2PA and which tags are inside."""
    kind_of(path)
    if missing_tools():
        raise RuntimeError(f"Missing: {', '.join(missing_tools())}. Run: brew install ffmpeg exiftool c2patool")
    _check_readable(path)
    return {"path": path, "c2pa": has_c2pa(path), "meta": leftover_meta(path)}
