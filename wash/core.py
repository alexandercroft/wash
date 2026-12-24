"""WASH. core: strips metadata (including C2PA) and makes altered copies of photos and videos.

Levels:
  1 - metadata only. Video is not re-encoded, photo pixels are not touched.
      Orientation and the ICC colour profile stay: without them a photo turns
      sideways or changes colour.
  2 - plus small edits: crop/zoom 1-3 %, colour, speed +-1-2 %, noise.
  3 - plus stronger ones: zoom 3-6 %, rotation +-0.6 deg, audio pitch, optional mirror.
  4 - a new 9:16 version of a video: another layout, its own headline, another start, other sound.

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

W, H = 1080, 1920  # level 4 frame
LAYOUTS = ("blur", "color", "tilt")
# background and headline colours, level 4
_COLORS = (("F2C230", "141414"), ("1D4ED8", "FFFFFF"), ("EDEAE2", "141414"), ("C8371E", "FFFFFF"),
           ("141414", "FFFFFF"), ("BFE3C8", "141414"), ("6D3FC0", "FFFFFF"), ("F4B6C2", "141414"))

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
    p = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path])
    data = json.loads(p.stdout)
    streams = data.get("streams", [])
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
    return {"w": w, "h": h, "dur": float(v.get("duration") or data.get("format", {}).get("duration", 0)),
            "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"), "vcodec": v.get("codec_name"),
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


def make_params(level: int, rng: random.Random, mirror: bool, w: int, h: int) -> dict:
    strong = level >= 3
    angle = rng.uniform(0.25, 0.6) * rng.choice((-1, 1)) if strong else 0.0
    zoom = rng.uniform(1.03, 1.06) if strong else rng.uniform(1.01, 1.03)
    if angle:  # enough zoom to hide black corners after rotation
        a = math.radians(abs(angle))
        need = math.cos(a) + (max(w, h) / min(w, h)) * math.sin(a)
        zoom = max(zoom, need + 0.005)
    return {
        "zoom": round(zoom, 4),
        "fx": round(rng.uniform(0.15, 0.85), 3),       # where to shift the frame along X
        "fy": round(rng.uniform(0.15, 0.85), 3),
        "angle": round(angle, 3),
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


def _vf(p: dict, w: int, h: int, video: bool) -> str:
    parts = []
    if p["mirror"]:
        parts.append("hflip")
    if p["angle"]:
        parts.append(f"rotate={p['angle']}*PI/180:c=black")
    z = p["zoom"]
    parts.append(f"crop=trunc(iw/{z}/2)*2:trunc(ih/{z}/2)*2:(iw-ow)*{p['fx']}:(ih-oh)*{p['fy']}")
    parts.append(f"scale={w}:{h}:flags=lanczos")
    parts.append(f"eq=brightness={p['brightness']}:contrast={p['contrast']}"
                 f":saturation={p['saturation']}:gamma={p['gamma']}")
    parts.append(f"noise=alls={p['noise']}:allf={'t+u' if video else 'u'}:all_seed={p['seed'] % 100000}")
    if video:
        parts.append(f"setpts=PTS/{p['speed']}")
        parts.append("format=yuv420p")
    return ",".join(parts)


def _af(p: dict, sr: int) -> str:
    parts = ["aresample=async=1:first_pts=0"]  # sound that starts later than the picture stays in place
    if p["pitch"] != 1.0:  # change pitch, keep duration
        parts += [f"asetrate={round(sr * p['pitch'])}", f"aresample={sr}", f"atempo={1 / p['pitch']:.5f}"]
    parts.append(f"atempo={p['speed']}")
    return ",".join(parts)


def _remix_video(src: str, dst: str, p: dict) -> None:
    info = probe(src)
    w, h = info["w"], info["h"]
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", _vf(p, w, h, True),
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
    _write_still(["ffmpeg", "-v", "error", "-y", "-i", upright, "-frames:v", "1",
                  "-vf", _vf(p, info["w"], info["h"], False), "-map_metadata", "-1", *q], dst)
    _wipe_image(dst, src, orientation=False)


# ---------- level 4: a new version of a video ----------

def _headline(text: str, color: str, shadow: bool, dst: str) -> None:
    """Transparent PNG of the whole frame with the headline at the top. macOS draws it, so emoji work."""
    import AppKit as ak
    x, y, w, h = 80, 190, W - 160, 290
    rgb = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    style = ak.NSMutableParagraphStyle.alloc().init()
    style.setAlignment_(ak.NSTextAlignmentCenter)
    attrs = {ak.NSForegroundColorAttributeName: ak.NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, 1),
             ak.NSParagraphStyleAttributeName: style}
    if shadow:
        sh = ak.NSShadow.alloc().init()
        sh.setShadowBlurRadius_(18)
        sh.setShadowColor_(ak.NSColor.colorWithWhite_alpha_(0, 0.7))
        attrs[ak.NSShadowAttributeName] = sh
    options = ak.NSStringDrawingUsesLineFragmentOrigin
    for size in range(88, 19, -4):
        attrs[ak.NSFontAttributeName] = ak.NSFont.systemFontOfSize_weight_(size, ak.NSFontWeightHeavy)
        s = ak.NSAttributedString.alloc().initWithString_attributes_(text, attrs)
        box = s.boundingRectWithSize_options_((w, 10000), options).size
        widest = max(ak.NSAttributedString.alloc().initWithString_attributes_(word, attrs).size().width
                     for word in text.split())
        # a long word goes to the next line in pieces rather than shrink the text further
        if box.height <= h and (widest <= w or size <= 52):
            break
    else:
        raise RuntimeError(f"Headline is too long: {text[:40]}")
    rep = ak.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, W, H, 8, 4, True, False, ak.NSDeviceRGBColorSpace, 0, 0)
    ak.NSGraphicsContext.saveGraphicsState()
    try:
        ak.NSGraphicsContext.setCurrentContext_(ak.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
        # the headline stands on the bottom edge of its box, next to the video
        s.drawWithRect_options_(((x, H - y - h), (w, box.height)), options)
    finally:
        ak.NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(ak.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(dst, True)


def make_version(i: int, rng: random.Random, first: int, mirror: bool, texts: list[str]) -> dict:
    """Edits for copy number i: layouts and colours go in turn, so neighbours never look alike."""
    p = make_params(3, rng, mirror, W, H)
    bg, ink = _COLORS[(first + i) % len(_COLORS)]
    layout = LAYOUTS[(first + i) % len(LAYOUTS)]
    return p | {"angle": round(rng.uniform(2, 3.5) * rng.choice((-1, 1)), 2) if layout == "tilt" else 0.0,
                "pitch": round(_away_from_one(rng, 0.96, 1.04, 0.02), 4),
                "layout": layout, "bg": bg, "ink": "FFFFFF" if layout == "blur" else ink,
                "size": round(rng.uniform(0.92, 1), 3), "dx": rng.randint(-40, 40), "dy": rng.randint(-25, 25),
                "text": texts[i % len(texts)] if texts else ""}


def _version_graph(p: dict, info: dict) -> str:
    top, bottom = (510, 1640) if p["text"] else (280, 1640)
    bw, bh = round(1000 * p["size"]), round((bottom - top) * p["size"])
    if p["angle"]:  # leave room for the corners
        bw, bh = round(bw * 0.92), round(bh * 0.95)
    z = p["zoom"]
    head = []
    if info["hdr"]:  # macOS turns HDR into ordinary colour
        head += ["format=p010le", "hwupload", "scale_vt=color_matrix=bt709:color_primaries=bt709:color_transfer=bt709",
                 "hwdownload", "format=p010le"]
    head += ["scale=trunc(iw*sar/2)*2:trunc(ih/2)*2", "setsar=1"] + (["hflip"] if p["mirror"] else [])
    head += [f"crop=trunc(iw/{z}/2)*2:trunc(ih/{z}/2)*2:(iw-ow)*{p['fx']}:(ih-oh)*{p['fy']}",
             f"eq=brightness={p['brightness']}:contrast={p['contrast']}:saturation={p['saturation']}:gamma={p['gamma']}",
             f"setpts=PTS/{p['speed']}", "format=yuv420p"]
    fit = f"scale={bw}:{bh}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    place = f"(W-w)/2+{p['dx']}:{(top + bottom) // 2 + p['dy']}-h/2"
    if p["layout"] == "blur":
        g = ("split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=14,"
             f"scale={W}:{H},eq=brightness=-0.12[bg];[b]{fit}[card];[bg][card]overlay={place}")
    else:
        turn = f",rotate={p['angle']}*PI/180:ow=rotw({p['angle']}*PI/180):oh=roth({p['angle']}*PI/180):c=0x{p['bg']}" if p["angle"] else ""
        g = (f"{fit},format=gbrp{turn},pad={W}:{H}:{place.replace('W', 'ow').replace('-w', '-iw').replace('-h/', '-ih/')}"
             f":color=0x{p['bg']}")
    g = "[0:v:0]" + ",".join(head) + "," + g
    if p["text"]:
        g += "[v];[v][1:v]overlay=0:0"
    return g + ",scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[out]"


def _version_video(src: str, dst: str, p: dict, start: float, mute: bool) -> None:
    info = probe(src)
    if info["dur"] - start < 1:
        raise RuntimeError("Nothing left: the video is shorter than the part to cut")
    cmd = ["ffmpeg", "-v", "error", "-y"]
    if info["hdr"]:
        cmd += ["-init_hw_device", "videotoolbox=vt", "-filter_hw_device", "vt"]
    cmd += ["-ss", str(start), "-i", src]
    if p["text"]:
        png = dst + ".png"
        _headline(p["text"], p["ink"], p["layout"] == "blur", png)
        cmd += ["-i", png]
    cmd += ["-filter_complex", _version_graph(p, info), "-map", "[out]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", *_sei_bsf("h264")]
    if info["audio"] and not mute:
        cmd += ["-map", "0:a:0", "-af", _af(p, info["sr"]), "-c:a", "aac", "-b:a", "192k"]
    _run([*cmd, "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
          "-movflags", "+faststart", dst])


# ---------- entry point ----------

def process(src: str, level: int, out_dir: str, copies: int = 1,
            mirror: bool = False, seed: int | None = None,
            texts: list[str] | None = None, start: float = 0, mute: bool = False) -> list[Result]:
    """texts, start (seconds to cut off) and mute work at level 4 only."""
    if level not in (1, 2, 3, 4):
        raise ValueError("Level must be 1, 2, 3 or 4")
    kind = kind_of(src)
    if level == 4 and kind != "video":
        raise RuntimeError("Level 4 is for videos only")
    if not 0 <= start < math.inf:
        raise ValueError("The start must be a number of seconds")
    texts = [t.strip() for t in texts or [] if t.strip()]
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

        if level == 4:
            ext = ".mp4"
            for t in texts:  # a bad headline must stop the work before the first copy
                _headline(t, "FFFFFF", False, os.path.join(tmpdir, "text.png"))
        first = rng.randrange(len(_COLORS) * len(LAYOUTS))
        results = []
        for i in range(copies):
            suffix = f"_L{level}" + (f"_{i + 1:02d}" if copies > 1 else "")
            tmp_out = os.path.join(tmpdir, f"out{suffix}{ext}")
            params = {}
            if level == 1:
                (_strip_video if kind == "video" else _strip_image)(work_src, tmp_out)
            elif level == 4:
                params = make_version(i, rng, first, mirror, texts)
                _version_video(work_src, tmp_out, params, start, mute)
            else:
                info = probe(work_src)
                params = make_params(level, rng, mirror, info["w"], info["h"])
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
