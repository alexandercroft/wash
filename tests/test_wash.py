"""Needs ffmpeg, exiftool and c2patool. Run: venv/bin/python -m unittest discover tests"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402

import app as server  # noqa: E402
from wash import core  # noqa: E402

P3 = "/System/Library/ColorSync/Profiles/Display P3.icc"


def sh(*cmd):
    return subprocess.run([str(c) for c in cmd], check=True, capture_output=True, text=True).stdout


def tag(path, name):
    return sh("exiftool", "-s3", "-n", f"-{name}", path).strip()


class WashTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.out = self.dir / "out"
        self.addCleanup(shutil.rmtree, self.dir)

    def photo(self, name="photo.jpg", size=(640, 360), mode="RGB", **save):
        path = self.dir / name
        im = Image.linear_gradient("L").resize(size).convert(mode)
        im.save(path, **save)
        return path

    def tagged(self, name="photo.jpg", orientation=6):
        path = self.photo(name, icc_profile=Path(P3).read_bytes())
        sh("exiftool", "-q", "-overwrite_original", "-n", f"-Orientation={orientation}", "-Make=Phone",
           "-Model=X", "-GPSLatitude=55.7", "-GPSLatitudeRef=N", "-XMP:CreatorTool=Tool", path)
        return path

    def video(self, name="clip.mp4", codec="libx264", extra=()):
        path = self.dir / name
        sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:d=1:r=25", "-f", "lavfi",
           "-i", "sine=d=1", "-c:v", codec, "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-metadata", "title=secret", "-metadata", "comment=made by me", *extra, path)
        return path

    def run_one(self, path, level, **kw):
        res = core.process(str(path), level, str(self.out), **kw)
        for r in res:
            self.assertTrue(r.ok, r.leftover)
        return res[0].out

    def test_level1_keeps_orientation(self):
        src = self.tagged()
        out = self.run_one(src, 1)
        self.assertEqual(tag(out, "Orientation"), "6")
        self.assertEqual(tag(out, "Make") + tag(out, "GPSLatitude") + tag(out, "CreatorTool"), "")
        self.assertEqual(Image.open(src).tobytes(), Image.open(out).tobytes())

    def test_icc_survives_all_levels(self):
        for name in ("a.jpg", "a.png", "a.webp"):
            src = self.tagged(name)
            for level in (1, 2, 3):
                with self.subTest(name=name, level=level):
                    self.assertIn("P3", tag(self.run_one(src, level), "ProfileDescription"))

    def test_heic_level1_ok(self):
        src = self.dir / "a.heic"
        sh("sips", "-s", "format", "heic", self.tagged(), "--out", src)
        self.assertNotEqual(tag(src, "GPSLatitude"), "")
        out = self.run_one(src, 1)
        self.assertEqual(tag(out, "GPSLatitude") + tag(out, "Make"), "")
        sh("sips", "-g", "pixelWidth", out)
        shape = lambda p: sh("sips", "-g", "pixelWidth", "-g", "pixelHeight", p).splitlines()[1:]  # noqa: E731
        self.assertEqual(shape(src), shape(out))
        self.assertTrue(self.run_one(src, 2).endswith(".jpg"))

    def test_iphone_heic_layers_are_not_leftovers(self):
        tags = [{"XMP-x:XMPToolkit": "XMP Core 6.0.0", "XMP-HDRGainMap:HDRGainMapVersion": 1,
                 "XMP-depthData:Quality": "high", "XMP-xmp:CreatorTool": "Tool", "GPS:GPSLatitude": 55}]
        with mock.patch.object(core.subprocess, "run", return_value=mock.Mock(stdout=json.dumps(tags))):
            self.assertEqual(core.leftover_meta("a.heic"), ["XMP-xmp:CreatorTool=Tool", "GPS:GPSLatitude=55"])
            self.assertEqual(len(core.leftover_meta("a.jpg")), 5)

    def test_remix_applies_orientation(self):
        for name in ("a.jpg", "a.png", "a.webp"):
            src = self.tagged(name)
            for level in (2, 3):
                with self.subTest(name=name, level=level):
                    out = self.run_one(src, level)
                    self.assertEqual(Image.open(out).size, (360, 640))
                    self.assertEqual(tag(out, "Orientation"), "")

    def test_broken_file_is_error(self):
        good = self.photo("good.jpg", quality=95).read_bytes()
        (self.dir / "cut.jpg").write_bytes(good[:len(good) // 2])
        clip = self.video(extra=("-movflags", "+faststart")).read_bytes()
        (self.dir / "cut.mp4").write_bytes(clip[:len(clip) // 2])
        for name in ("text.jpg", "text.png", "text.mp4", "text.heic"):
            (self.dir / name).write_text("not a picture")
        (self.dir / "empty.jpg").touch()
        for name in ("text.jpg", "text.png", "text.mp4", "text.heic", "empty.jpg", "cut.jpg", "cut.mp4"):
            path = str(self.dir / name)
            with self.subTest(name=name):
                with self.assertRaises(RuntimeError):
                    core.check(path)
                for level in (1, 2, 3):
                    with self.assertRaises(RuntimeError):
                        core.process(path, level, str(self.out))
        self.assertFalse(self.out.exists() and list(self.out.iterdir()))

    def test_check_sees_all_places(self):
        png, jpg = self.photo("a.png"), self.photo("a.jpg")
        sh("exiftool", "-q", "-overwrite_original", "-PNG:Author=Ivan", png)
        sh("exiftool", "-q", "-overwrite_original", "-Comment=shot in Berlin", jpg)
        with open(jpg, "ab") as f:
            f.write(b"SECRET OWNER")
        mp4 = self.video(extra=("-metadata", "creation_time=2026-01-02T03:04:05Z"))
        for path, words in ((png, ["Author"]), (jpg, ["Comment", "Trailer"]), (mp4, ["CreateDate", "signature"])):
            with self.subTest(path=path.name):
                found = " ".join(core.check(str(path))["meta"])
                for word in words:
                    self.assertIn(word, found)
                self.run_one(path, 1)

    def test_percent_in_name(self):
        for name in ("my%20file.jpg", "p%d.jpg", "-x%f.jpg"):
            src = self.tagged("tmp.jpg").rename(self.dir / name)
            with self.subTest(name=name):
                out = self.run_one(src, 1)
                self.assertEqual(Path(out).name, src.stem + "_L1.jpg")
                self.assertEqual(Image.open(out).getexif().get(274), 6)
                self.run_one(src, 2)

    def test_level1_keeps_tracks(self):
        srt = self.dir / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nhello\n")
        src = self.dir / "two.mp4"
        clip = self.video()
        sh("ffmpeg", "-v", "error", "-i", clip, "-i", srt, "-map", "0:v", "-map", "0:a", "-map", "0:a",
           "-map", "1", "-c", "copy", "-c:s", "mov_text", src)
        kinds = sh("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                   self.run_one(src, 1)).split()
        self.assertEqual(kinds, ["video", "audio", "audio", "subtitle"])

    def test_unsupported_images_refused(self):
        frames = [Image.new("RGB", (64, 64), c) for c in ("red", "blue")]
        frames[0].save(self.dir / "move.webp", save_all=True, append_images=frames[1:])
        self.photo("cmyk.jpg", mode="CMYK")
        Image.new("RGBA", (64, 64), (255, 0, 0, 90)).save(self.dir / "clear.png")
        for name in ("move.webp", "cmyk.jpg", "clear.png"):
            for level in (2, 3):
                with self.subTest(name=name, level=level), self.assertRaisesRegex(RuntimeError, "only level 1"):
                    core.process(str(self.dir / name), level, str(self.out))
            self.run_one(self.dir / name, 1)
        self.assertEqual(len(list(self.out.iterdir())), 3)

    def test_level1_video_bitexact(self):
        def frames(path):
            text = sh("ffmpeg", "-v", "error", "-i", path, "-map", "0", "-f", "framemd5", "-")
            return [line.split(",")[-1] for line in text.splitlines() if not line.startswith("#")]
        for name, codec, extra in (("a.mp4", "libx264", ()), ("b.mov", "libx265", ("-tag:v", "hvc1"))):
            with self.subTest(codec=codec):
                src = self.video(name, codec, extra)
                out = self.run_one(src, 1)
                self.assertEqual(frames(src), frames(out))
                self.assertEqual(tag(out, "Title") + tag(out, "Comment"), "")

    def test_rotated_video(self):
        src = self.dir / "turned.mp4"
        sh("ffmpeg", "-v", "error", "-display_rotation", "90", "-i", self.video(), "-c", "copy", src)
        for level in (1, 2, 3):
            info = core.probe(self.run_one(src, level))
            self.assertEqual((info["w"], info["h"]), (180, 320))

    def test_copies_differ(self):
        res = core.process(str(self.video()), 2, str(self.out), copies=3)
        self.assertEqual(len({Path(r.out).read_bytes() for r in res}), 3)
        self.assertTrue(all(r.ok for r in res))

    def test_edits_stay_invisible(self):
        from PIL import Image
        src = self.dir / "flat.png"
        Image.new("RGB", (540, 960), (128, 128, 128)).save(src)
        for level, limit in ((2, 14), (3, 30)):
            for seed in range(4):
                r = core.process(str(src), level, str(self.out), seed=seed)[0]
                im = Image.open(r.out).convert("L").reduce(4)  # grain averages out, spots and lines stay
                lo, hi = im.getextrema()
                self.assertLess(hi - lo, limit)  # also fails on black corners
        lines = self.dir / "line.png"
        im = Image.new("RGB", (540, 960), "white")
        im.paste("black", (0, 470, 540, 490))
        im.save(lines)
        for seed in range(6):  # a line of text must not look tilted
            im = Image.open(core.process(str(lines), 3, str(self.out), seed=seed)[0].out).convert("L")
            ys = []
            for x in (0, 530):
                column = im.crop((x, 0, x + 10, 960)).resize((1, 960)).tobytes()
                ys.append(next(y for y, v in enumerate(column) if v < 128))
            self.assertLess(abs(ys[0] - ys[1]), 14)

    def test_slow_zoom_never_jumps(self):
        src, small = self.dir / "still.mp4", self.dir / "small.gray"
        sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=360x640:d=8:r=25",
           "-vf", "drawbox=x=30:y=0:w=20:h=640:color=black:t=fill", "-pix_fmt", "yuv420p", src)
        out = core.process(str(src), 3, str(self.out), seed=5)[0].out
        sh("ffmpeg", "-v", "error", "-i", out, "-vf", "crop=120:40:0:300,scale=120:1:flags=area,format=gray",
           "-f", "rawvideo", small)
        data = small.read_bytes()
        rows = [data[i:i + 120] for i in range(0, len(data), 120)]
        pos = [sum(x * (255 - v) for x, v in enumerate(r) if v < 200) / sum(255 - v for v in r if v < 200) for r in rows]
        self.assertGreater(max(pos) - min(pos), 0.5)  # it moves
        self.assertLess(max(abs(a - b) for a, b in zip(pos, pos[1:])), 0.5)  # but less than a pixel a frame

    def test_late_sound_stays_in_place(self):
        src = self.dir / "late.mp4"
        sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=360x640:d=5:r=25", "-itsoffset", "3",
           "-f", "lavfi", "-i", "sine=d=2", "-pix_fmt", "yuv420p", src)
        for level in (2, 3):
            r = core.process(str(src), level, str(self.out), seed=3)[0]
            log = subprocess.run(["ffmpeg", "-i", r.out, "-af", "silencedetect=n=-40dB:d=0.5", "-f", "null", "-"],
                                 capture_output=True, text=True).stderr
            begins = float(log.split("silence_end: ")[1].split()[0])
            self.assertAlmostEqual(begins, 3 / r.params["speed"], delta=0.08)

    def test_source_and_old_output_untouched(self):
        src = self.tagged("фото с пробелом.jpg")
        before = src.read_bytes()
        first = Path(self.run_one(src, 1))
        kept = first.read_bytes()
        for level in (1, 2, 3):
            self.assertNotEqual(self.run_one(src, level), str(first))
        self.assertEqual((src.read_bytes(), first.read_bytes()), (before, kept))

    def test_missing_tool_named(self):
        src = str(self.photo())
        with mock.patch.object(core.shutil, "which", side_effect=lambda t: None if t == "c2patool" else t):
            for call in (lambda: core.check(src), lambda: core.process(src, 1, str(self.out))):
                with self.assertRaisesRegex(RuntimeError, "c2patool.*brew install"):
                    call()

    def test_install_refuses_protected_folder(self):
        folder = self.dir / "Downloads" / "wash"
        folder.mkdir(parents=True)
        shutil.copy(ROOT / "install.sh", folder)
        p = subprocess.run(["bash", str(folder / "install.sh")], capture_output=True, text=True,
                           env={**os.environ, "HOME": os.path.realpath(self.dir)}, cwd=os.path.realpath(folder))
        self.assertEqual(p.returncode, 1)
        self.assertIn("Move this folder", p.stderr)

    def test_launcher_reports_moved_folder(self):
        text = (ROOT / "install.sh").read_text()
        launcher = self.dir / "run"
        launcher.write_text("DIR=/nowhere/wash\n" + text.split("cat <<'RUN'\n")[1].split("\nRUN\n")[0])
        fake = self.dir / "bin"
        fake.mkdir()
        (fake / "osascript").write_text('#!/bin/bash\necho "${@: -1}"\n')
        (fake / "osascript").chmod(0o755)
        p = subprocess.run(["bash", str(launcher)], capture_output=True, text=True,
                           env={"PATH": f"{fake}:/usr/bin:/bin"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("run install.sh again", p.stdout)

    def test_c2pa_removed(self):
        manifest = self.dir / "m.json"
        manifest.write_text(json.dumps({"alg": "es256", "claim_generator": "test/1", "assertions": [
            {"label": "c2pa.actions", "data": {"actions": [{"action": "c2pa.created",
                "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture"}]}}]}))
        heic = self.dir / "s.heic"
        sh("sips", "-s", "format", "heic", self.photo(), "--out", heic)
        for src in (self.photo("s.jpg"), self.photo("s.png"), self.photo("s.webp"), heic, self.video("s.mp4")):
            signed = self.dir / f"signed{src.suffix}"
            sh("c2patool", src, "-m", manifest, "-o", signed)
            self.assertTrue(core.check(str(signed))["c2pa"], src.name)
            for level in (1, 2):
                with self.subTest(name=src.name, level=level):
                    self.assertFalse(core.check(self.run_one(signed, level))["c2pa"])

    def test_unsupported_extension_api(self):
        with mock.patch.object(server, "OUTPUT_DIR", str(self.out)):
            client = server.app.test_client()
            client.post("/api/process", base_url="http://127.0.0.1", data={"files": [
                (io.BytesIO(b"x"), "a.gif"), (io.BytesIO(self.photo().read_bytes()), "b.jpg")]})
            for _ in range(100):
                jobs = {j["name"]: j for j in client.get("/api/jobs", base_url="http://127.0.0.1").json}
                if jobs["b.jpg"]["status"] in ("done", "error"):
                    break
                time.sleep(0.1)
        self.assertIn(".gif", jobs["a.gif"]["error"])
        self.assertEqual(jobs["b.jpg"]["status"], "done", jobs["b.jpg"]["error"])

    def test_other_sites_are_refused(self):
        client = server.app.test_client()
        ask = lambda host, **h: client.get("/api/jobs", base_url=f"http://{host}", headers=h).status_code  # noqa: E731
        self.assertEqual(ask("127.0.0.1:8960"), 200)
        self.assertEqual(ask("evil.example"), 403)
        self.assertEqual(ask("127.0.0.1:8960", Origin="https://evil.example"), 403)

    def test_partial_output_never_visible(self):
        code = ("import sys,threading,time;sys.path.insert(0,sys.argv[1]);from wash import core;"
                "threading.Thread(target=core.process,args=(sys.argv[2],3,sys.argv[3],20),daemon=True).start();"
                "time.sleep(2);print(*core._tmpdirs)")
        src = self.video()
        before = src.read_bytes()
        p = subprocess.run([sys.executable, "-c", code, str(ROOT), str(src), str(self.out)],
                           capture_output=True, text=True)
        self.assertTrue(p.stdout.strip(), p.stderr)
        self.assertFalse(os.path.exists(p.stdout.strip()))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(src.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
