# WASH.

**English** · [Русский](README.ru.md)

<p align="center"><img src="assets/preview.png" alt="WASH window: drop files, choose a level, see the result" width="720"></p>

A free Mac app with two jobs:

- **Makes new versions of your Reels.** Copies differ in layout, colour, speed and pitch. Add a headline for each one, cut the start or remove the sound: handy for Instagram Trial Reels.
- **Removes metadata** from photos and videos: GPS coordinates, phone model, dates, editing software, prompts and C2PA.

Everything runs on your Mac. Originals are never changed.

## Install

You need a Mac and [Homebrew](https://brew.sh). Paste this into Terminal:

```bash
git clone https://github.com/alexandercroft/wash ~/Apps/wash && ~/Apps/wash/install.sh
```

The script installs what is missing (FFmpeg, ExifTool, c2patool, Python) and creates
`~/Applications/WASH.app`. Open it like any other app. If you would rather not use Terminal, give this
page to Claude Code or Codex and ask it to install WASH: the steps for it are in [AGENTS.md](AGENTS.md).

Keep the folder outside Documents, Desktop and Downloads: macOS does not let an app start from there.

## Use

1. Drop photos or videos into the window: MP4, MOV, M4V, JPG, PNG, WebP, HEIC.
2. Choose a level.
3. Press **Wash**. Results go to `~/Downloads/WASH`.

| Level | What changes |
|---|---|
| **1 · Metadata** | Tags only. Pixels and sound stay exactly the same |
| **2 · Light** | Also crop 1–3%, colour, speed ±1–2%, a little noise |
| **3 · Strong** | Also zoom 3–6%, rotation up to 0.6°, audio pitch, optional mirror |
| **4 · Version** | Video only. A new 9:16 frame: the video on a blurred, coloured or tilted card, with your headline, different pitch and speed. You can cut the start and remove the sound |

On levels 2, 3 and 4 you can make up to 20 copies at once, each with its own edits.
**Check only** shows what is inside a file and changes nothing.

After processing, WASH checks every result with ExifTool and c2patool. A green tick means they found
no C2PA and no tags that tell who made the file, where or with what.

## New versions for Trial Reels

Type one headline per line: line 1 goes to copy 1, line 2 to copy 2. Layouts and colours change from copy to copy.

How much does an edit change the picture? I compared frames of three videos with the image model built
into macOS (0 is the same frame, two different videos give about 1.03):

| Edit | Difference |
|---|---|
| Saving the file again, new metadata | 0.08 |
| Invisible grid over the picture | 0.13 |
| Levels 2 and 3 | about 0.3 |
| **Level 4** | **0.75** |

So WASH does not draw invisible grids and does not write fake CapCut or Final Cut tags: they do not change the picture.
This is my own small test, not Instagram's check. Instagram [says](https://help.instagram.com/1013292530224018) a trial reel
may get limited reach if it detects content you shared before, so give every version its own idea, not only its own frame.

## What stays, and what WASH does not do

- **Colour profile and photo orientation stay** on level 1. Without them a photo changes colour or turns sideways. The profile name (for example, Display P3) can hint at the maker of the device.
- **iPhone HEIC keeps its depth map and HDR layer** on level 1, with their technical data. Level 2 turns HEIC into a plain JPG.
- **Invisible watermarks stay.** SynthID and similar marks live in the pixels and are not metadata.
- **WASH does not promise that a platform will treat a copy as unique**, and it does not beat AI detectors.
- Levels 2, 3 and 4 save video as 8-bit H.264 with one audio track and no subtitles, so HDR video loses quality. Level 4 turns HDR into ordinary colour. Transparent, animated and CMYK pictures work on level 1 only.
- An Ultra HDR JPG can lose its HDR layer and open as a regular photo.

Use it on your own files. If a platform asks you to label AI content, label it: removing C2PA does not cancel that rule.

## Terminal

```bash
cd ~/Apps/wash
venv/bin/python cli.py check photo.jpg
venv/bin/python cli.py clean photo.jpg clip.mp4 --level 2 --copies 3
venv/bin/python cli.py clean clip.mp4 --level 4 --copies 2 --text "First angle" --text "Second angle" --start 1.5
```

Add `--json` for machine-readable output. The exit code is 1 if any file failed.

## Update and remove

```bash
git -C ~/Apps/wash pull && ~/Apps/wash/install.sh
```

To remove WASH, delete `~/Apps/wash` and `~/Applications/WASH.app`.

## FAQ

**Do my files go to the internet?**
No. The window talks to a server inside your Mac. The internet is needed only for installation.

**Does it work on Windows?**
No, only on macOS.

**Does level 1 reduce quality?**
No. The picture and the sound are copied, not re-encoded.

**The app says the folder was moved.**
Run `install.sh` again in the new place.

## More tools by the author

- [The TET](https://github.com/alexandercroft/the-tet) — downloads media from YouTube, Instagram, TikTok, Threads and Telegram
- [SCRIBE](https://github.com/alexandercroft/scribe) — turns audio and video into text on your Mac
- [Telegram media bot](https://github.com/alexandercroft/telegram-media-bot) — your own bot: a link in, a file or a transcript out
- [FFMPEG Converter](https://github.com/alexandercroft/ffmpeg-converter) — converts media to MOV, MP3 or WAV
- [SCOUT](https://github.com/alexandercroft/scout) — collects a competitor's public content and builds a dossier
- [AI video editing](https://github.com/alexandercroft/ai-video-editing) — how to edit video with Claude Code or Codex

## Author

**Alexander Croft (Александр Крофт)** — blogger and teacher: Reels, personal brand and AI for content.

[alexandercroft.com](https://alexandercroft.com) · [YouTube](https://www.youtube.com/channel/UCBrvDDFaPYonf-a8apTNDpA) · [Telegram](https://t.me/alexandercroft1) · [Instagram](https://instagram.com/alexandercroft)

## License

[MIT](LICENSE)
