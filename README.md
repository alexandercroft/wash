# WASH.

**English** · [Русский](README.ru.md)

<p align="center"><img src="assets/preview.png" alt="WASH window: drop files, choose a level, see the result" width="720"></p>

A free Reels uniquifier and metadata remover for Mac:

- **Makes unique copies of videos and photos.** Up to 20 copies with small edits to the frame, colour, speed and sound. To the eye it is the same video: no borders, no captions, no jumps.
- **Removes metadata:** GPS coordinates, phone model, dates, editing software, prompts and C2PA.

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
| **2 · Light** | Also zoom 1.5–3%, slight perspective, colour, speed ±1–2%, equalizer, a little grain, a barely visible grid and texture |
| **3 · Strong** | The same but stronger: zoom 5–8%, rotation up to 0.6°, a slow smooth zoom, slightly darker corners, different audio pitch. Optional mirror |

On levels 2 and 3 you can make up to 20 copies at once, each with its own edits.
**Check only** shows what is inside a file and changes nothing.

After processing, WASH checks every result with ExifTool and c2patool. A green tick means they found
no C2PA and no tags that tell who made the file, where or with what.

## How much the picture changes

I took 18 frames from three videos, processed them and compressed them as an upload would. Then I compared
fingerprints built the way Meta's open PDQ algorithm builds them. Out of 256 bits, this many differ:

| Edit | Bits |
|---|---|
| Saving the file again, new metadata | 1 |
| Only a grid, only noise or only colour | 1–2 |
| Level 2 | 34 |
| **Level 3** | **81** |

PDQ suggests treating pictures up to 31 bits apart as the same. Level 3 passed that mark on every frame, level 2 on about half.
This is my own small test, not Instagram's check: how it compares videos is not public. Stronger neural networks still recognise the video after level 3.

## What stays, and what WASH does not do

- **Colour profile and photo orientation stay** on level 1. Without them a photo changes colour or turns sideways. The profile name (for example, Display P3) can hint at the maker of the device.
- **iPhone HEIC keeps its depth map and HDR layer** on level 1, with their technical data. Level 2 turns HEIC into a plain JPG.
- **Invisible watermarks stay.** SynthID and similar marks live in the pixels and are not metadata.
- **WASH does not promise that a platform will treat a copy as unique**, and it does not beat AI detectors.
- Levels 2 and 3 save video as 8-bit H.264 with one audio track and no subtitles, so HDR video loses quality. Transparent, animated and CMYK pictures work on level 1 only.
- An Ultra HDR JPG can lose its HDR layer and open as a regular photo.

Use it on your own files. If a platform asks you to label AI content, label it: removing C2PA does not cancel that rule.

## Terminal

```bash
cd ~/Apps/wash
venv/bin/python cli.py check photo.jpg
venv/bin/python cli.py clean photo.jpg clip.mp4 --level 2 --copies 3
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
