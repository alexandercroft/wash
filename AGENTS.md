# AGENTS.md: install and run WASH for the user

WASH is a macOS app that removes metadata and C2PA from photos and videos. It needs macOS and Homebrew.

## Install

1. If `brew` is missing, ask the user to install it from https://brew.sh. It asks for their password; never ask for the password in chat.
2. Clone outside Documents, Desktop and Downloads, then run the installer:

```bash
git clone https://github.com/alexandercroft/wash ~/Apps/wash && ~/Apps/wash/install.sh
```

3. Check it: `~/Apps/wash/venv/bin/python -m unittest discover ~/Apps/wash/tests` ends with `OK`.
4. Open it: `open ~/Applications/WASH.app`.

## Use from the terminal

```bash
~/Apps/wash/venv/bin/python ~/Apps/wash/cli.py check FILE --json
~/Apps/wash/venv/bin/python ~/Apps/wash/cli.py clean FILE --level 1 --out DIR --json
```

Level 1 removes tags and keeps the pixels. Levels 2 and 3 also edit the picture and accept `--copies 1..20`.
Level 4 is for videos only: it makes new 9:16 versions with other layouts. It also takes `--text` (repeat it: one headline per copy), `--start SEC` and `--mute`.
`"ok": true` means ExifTool and c2patool found nothing. Originals are never changed.

## Tell the user the truth

- SynthID and other marks inside pixels are not removed.
- A copy is not guaranteed to count as unique, and AI detectors are not fooled.
- Level 1 keeps the colour profile and the orientation. iPhone HEIC also keeps its depth map and HDR layer.

## Code

`wash/core.py` does the work, `app.py` is the local server, `desktop.py` is the window, `cli.py` is the terminal version.
