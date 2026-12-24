#!/bin/bash
# Installs what WASH needs and builds ~/Applications/WASH.app. Safe to run again.
set -e
cd "$(dirname "$0")"
DIR="$(pwd -P)"
REAL_HOME="$(cd "$HOME" && pwd -P)"
APPS="${WASH_APPS_DIR:-$HOME/Applications}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

case "$DIR/" in
  "$REAL_HOME/Documents/"*|"$REAL_HOME/Desktop/"*|"$REAL_HOME/Downloads/"*)
    echo "macOS does not let an app start from Documents, Desktop or Downloads." >&2
    echo "Move this folder, for example to ~/Apps/wash, and run install.sh there." >&2
    exit 1;;
esac
[ "$(uname)" = "Darwin" ] || { echo "WASH runs on macOS only." >&2; exit 1; }

formulas=""
command -v ffmpeg   >/dev/null 2>&1 || formulas="$formulas ffmpeg"
command -v exiftool >/dev/null 2>&1 || formulas="$formulas exiftool"
command -v c2patool >/dev/null 2>&1 || formulas="$formulas c2patool"
new_enough() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; }
new_enough python3 || formulas="$formulas python"
if [ -n "$formulas" ]; then
  if ! command -v brew >/dev/null 2>&1; then
    echo "Missing:$formulas. Install Homebrew from https://brew.sh and run install.sh again." >&2
    exit 1
  fi
  echo "Installing with Homebrew:$formulas"
  # shellcheck disable=SC2086
  brew install $formulas
fi

new_enough venv/bin/python || python3 -m venv --clear venv
venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt

APP="$APPS/WASH.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp assets/icon.icns "$APP/Contents/Resources/icon.icns"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>WASH</string>
  <key>CFBundleIdentifier</key><string>com.alexandercroft.wash</string>
  <key>CFBundleShortVersionString</key><string>1.2</string>
  <key>CFBundleVersion</key><string>1.2</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>run</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
{
  echo '#!/bin/bash'
  printf 'DIR=%q\n' "$DIR"
  cat <<'RUN'
say() { osascript -e 'on run a' -e 'display dialog (item 1 of a) with title "WASH" buttons {"OK"} default button 1' -e 'end run' "$1"; }
if [ ! -x "$DIR/run.sh" ]; then
  say "The WASH folder was moved or deleted: $DIR. Open its new location and run install.sh again."
  exit 1
fi
log="$(mktemp -t wash)"
"$DIR/run.sh" 2>"$log" || { say "WASH did not start. $(tail -n 2 "$log")"; exit 1; }
RUN
} > "$APP/Contents/MacOS/run"
chmod +x "$APP/Contents/MacOS/run"
touch "$APP"
echo "Done. Open $APP"
