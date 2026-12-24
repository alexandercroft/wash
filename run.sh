#!/bin/bash
# WASH. `./run.sh` opens the window, `./run.sh server` only serves http://127.0.0.1:8960
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

missing=""
for t in ffmpeg ffprobe exiftool c2patool; do
  command -v "$t" >/dev/null 2>&1 || missing="$missing $t"
done
if [ -n "$missing" ]; then
  echo "Missing:$missing. Run: brew install ffmpeg exiftool c2patool" >&2
  exit 1
fi
if [ ! -x venv/bin/python ]; then
  echo "WASH is not installed yet. Run: $PWD/install.sh" >&2
  exit 1
fi

[ "$1" = "server" ] && exec venv/bin/python app.py
exec venv/bin/python desktop.py
