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

    def test_source_and_old_output_untouched(self):
        src = self.tagged("фото с пробелом.jpg")
        before = src.read_bytes()
        first = Path(self.run_one(src, 1))
        kept = first.read_bytes()
        for level in (1, 2, 3):
            self.assertNotEqual(self.run_one(src, level), str(first))
        self.assertEqual((src.read_bytes(), first.read_bytes()), (before, kept))

    def version(self, src, **kw):
        res = core.process(str(src), 4, str(self.out), **kw)
        for r in res:
            self.assertTrue(r.ok, r.leftover)
            info = core.probe(r.out)
            self.assertEqual((info["w"], info["h"], info["vcodec"]), (1080, 1920, "h264"))
            self.assertTrue(r.out.endswith(".mp4"))
        return res

    def frame(self, path, at=0.3):
        png = self.dir / "frame.png"
        sh("ffmpeg", "-v", "error", "-y", "-ss", at, "-i", path, "-frames:v", "1", png)
        return Image.open(png).convert("RGB")

    def plain(self, name="plain.mp4", size="360x640", color="0x00FF00", extra=()):
        path = self.dir / name
        sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s={size}:d=1:r=25",
           "-pix_fmt", "yuv420p", *extra, path)
        return path

    def test_version_layouts(self):
        res = self.version(self.video(name="a.mov"), copies=6)
        self.assertEqual({r.params["layout"] for r in res[:3]}, set(core.LAYOUTS))
        self.assertEqual(len({r.params["bg"] for r in res}), 6)
        self.assertEqual(len({Path(r.out).read_bytes() for r in res}), 6)
        self.assertTrue(all(core.probe(r.out)["audio"] for r in res))

    def test_version_headlines(self):
        res = self.version(self.video(), copies=3, texts=["one", "  ", "two"], seed=1)
        self.assertEqual([r.params["text"] for r in res], ["one", "two", "one"])
        self.assertEqual(self.version(self.video("b.mp4"))[0].params["text"], "")

    def test_headline_fits(self):
        png = str(self.dir / "t.png")
        for text in ("Коротко", "100% «честно»: it's 🤯 \\ {x}", "очень длинный заголовок " * 6,
                     "Сверхдлинноесловобезпробелов" * 2, "温泉に入れ墨で入れる場所を探している人へ伝えたいことがあります", "🔥" * 30):
            with self.subTest(text=text[:20]):
                core._headline(text, "FFFFFF", False, png)
                im = Image.open(png)
                self.assertEqual(im.size, (1080, 1920))
                x0, y0, x1, y1 = im.getchannel("A").getbbox()
                self.assertGreater(y1 - y0, 35 if text == "Коротко" else 80)  # large, in several lines
                self.assertTrue(70 <= x0 and x1 <= 1010 and 180 <= y0 and y1 <= 490, (x0, y0, x1, y1))
        with self.assertRaisesRegex(RuntimeError, "too long: слово"):
            core.process(str(self.video()), 4, str(self.out), copies=2, texts=["ok", "слово " * 500])
        self.assertFalse(list(self.out.iterdir()))

    def test_version_start(self):
        src = self.dir / "cut.mp4"  # red and silent for a second, then green with a tone
        sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=360x640:d=1:r=25", "-f", "lavfi", "-i",
           "color=0x00FF00:s=360x640:d=2:r=25", "-f", "lavfi", "-i", "sine=d=3", "-filter_complex",
           "[0][1]concat[v];[2]volume=0:enable='lt(t,1)'[a]", "-map", "[v]", "-map", "[a]", "-pix_fmt", "yuv420p", src)
        r = self.version(src, start=1)[0]
        self.assertAlmostEqual(core.probe(r.out)["dur"], 2 / r.params["speed"], delta=0.12)
        red, green, _ = self.frame(r.out, 0).getpixel((540, 960))
        self.assertGreater(green, red + 80)
        level = sh("ffmpeg", "-v", "error", "-t", "0.2", "-i", r.out, "-af",
                   "astats=metadata=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-", "-f", "null", "-")
        self.assertGreater(float(level.strip().splitlines()[-1].split("=")[1]), -40)
        for start in (2.5, 99, -1, float("nan"), float("inf")):
            with self.subTest(start=start), self.assertRaises((RuntimeError, ValueError)):
                core.process(str(src), 4, str(self.out), start=start)
        self.assertEqual(len(list(self.out.iterdir())), 1)
        long = self.dir / "long.mp4"  # the sound goes on after the picture ends
        sh("ffmpeg", "-v", "error", "-i", self.plain(), "-f", "lavfi", "-i", "sine=d=5", "-c:v", "copy", long)
        with self.assertRaisesRegex(RuntimeError, "Nothing left"):
            core.process(str(long), 4, str(self.out), start=2)

    def test_late_sound_stays_in_place(self):
        src = self.dir / "late.mp4"
        sh("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=360x640:d=5:r=25", "-itsoffset", "3",
           "-f", "lavfi", "-i", "sine=d=2", "-pix_fmt", "yuv420p", src)
        for level in (3, 4):
            r = core.process(str(src), level, str(self.out), seed=3)[0]
            log = subprocess.run(["ffmpeg", "-i", r.out, "-af", "silencedetect=n=-40dB:d=0.5", "-f", "null", "-"],
                                 capture_output=True, text=True).stderr
            begins = float(log.split("silence_end: ")[1].split()[0])
            self.assertAlmostEqual(begins, 3 / r.params["speed"], delta=0.08)

    def test_version_sound(self):
        self.assertFalse(core.probe(self.version(self.video(), mute=True)[0].out)["audio"])
        self.assertFalse(core.probe(self.version(self.plain())[0].out)["audio"])

    def test_version_shapes(self):
        turned = self.dir / "turned.mp4"
        sh("ffmpeg", "-v", "error", "-display_rotation", "90", "-i", self.plain("w.mp4", "640x360"), "-c", "copy", turned)
        wide = self.plain("sar.mp4", "360x360", extra=("-vf", "setsar=16/9"))
        for src, ratio in ((self.plain("v.mp4"), 9 / 16), (self.plain("h.mp4", "640x360"), 16 / 9),
                           (self.plain("s.mp4", "360x360"), 1), (turned, 9 / 16), (wide, 16 / 9)):
            with self.subTest(name=src.name):
                r = next(r for r in self.version(src, copies=3, seed=2) if r.params["layout"] == "color")
                im = self.frame(r.out)
                green = [(x, y) for x in range(0, 1080, 4) for y in range(0, 1920, 4)
                         if (p := im.getpixel((x, y)))[1] > 200 and p[0] < 90 and p[2] < 90]
                xs, ys = [x for x, _ in green], [y for _, y in green]
                self.assertAlmostEqual((max(xs) - min(xs)) / (max(ys) - min(ys)), ratio, delta=ratio * 0.04)
                self.assertTrue(0 < min(xs) and max(xs) < 1076 and 200 < min(ys) and max(ys) < 1700)

    def test_version_video_only(self):
        with self.assertRaisesRegex(RuntimeError, "videos only"):
            core.process(str(self.photo()), 4, str(self.out))

    def test_version_hdr(self):
        hdr, turned = self.dir / "hdr.mov", self.dir / "hdr-turned.mov"
        sh("ffmpeg", "-v", "error", "-i", self.plain("sdr.mov", "640x360", "0xC03020"), "-vf",
           "format=p010le,setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
           "-c:v", "hevc_videotoolbox", "-profile:v", "main10", "-tag:v", "hvc1", hdr)
        sh("ffmpeg", "-v", "error", "-display_rotation", "90", "-i", hdr, "-c", "copy", turned)
        self.assertTrue(core.probe(str(turned))["hdr"])
        res = self.version(turned, copies=3, seed=2)
        for r in res:
            self.assertEqual(sh("ffprobe", "-v", "error", "-show_entries", "stream=color_transfer,pix_fmt",
                                "-of", "csv=p=0", r.out).strip(), "yuv420p,bt709")
        tags = "setparams=color_primaries=bt2020:color_trc=%s:colorspace=bt2020nc"
        for name, trc, codec in (("8bit.mp4", "smpte2084", ("libx264", "-pix_fmt", "yuv420p")),
                                 ("prores.mov", "arib-std-b67", ("prores_ks", "-pix_fmt", "yuv422p10le"))):
            other = self.dir / name
            sh("ffmpeg", "-v", "error", "-i", self.dir / "sdr.mov", "-vf", tags % trc, "-c:v", *codec, other)
            self.assertTrue(core.probe(str(other))["hdr"])
            self.version(other)
        im = self.frame(next(r.out for r in res if r.params["layout"] == "color"))
        r, g, _ = im.getpixel((540, 960))
        self.assertGreater(r, g + 60)
        side = zip(im.getpixel((90, 960)), im.getpixel((10, 10)))
        self.assertLess(max(abs(a - b) for a, b in side), 12)  # the video stands upright

    def test_version_api(self):
        with mock.patch.object(server.core, "process", return_value=[]) as process:
            client = server.app.test_client()
            for start in ("1,5", "x", ""):
                client.post("/api/process", base_url="http://127.0.0.1", data={
                    "files": (io.BytesIO(b"x"), "a.mp4"), "level": "4", "copies": "2",
                    "texts": "раз\nдва", "start": start, "mute": "1"})
            for _ in range(50):
                if process.call_count == 3:
                    break
                time.sleep(0.1)
        kw = [c.kwargs for c in process.call_args_list]
        self.assertEqual([k["start"] for k in kw], [1.5, -1.0, 0.0])
        self.assertEqual((kw[0]["texts"], kw[0]["mute"]), (["раз", "два"], True))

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
