#!/bin/bash
# Build SheroTalker.app from the sources in this directory.
# Run install.command first (it needs the virtualenv and the model).
set -u
cd "$(dirname "$0")" || exit 1

APP_NAME="SheroTalker"
BUNDLE_ID="io.github.overmarslee-pixel.sherotalker"
DATA="$HOME/Library/Application Support/$APP_NAME"
APP="$PWD/$APP_NAME.app"

if [ ! -x "$DATA/venv/bin/python" ]; then
  echo "Virtualenv not found. Run install.command first."
  exit 1
fi

echo "Building $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# ---------- Info.plist ----------
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>zh_CN</string>
	<key>CFBundleDisplayName</key>
	<string>$APP_NAME</string>
	<key>CFBundleName</key>
	<string>$APP_NAME</string>
	<key>CFBundleExecutable</key>
	<string>$APP_NAME</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>$BUNDLE_ID</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>1.0</string>
	<key>CFBundleVersion</key>
	<string>1</string>
	<key>LSMinimumSystemVersion</key>
	<string>11.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSHighResolutionCapable</key>
	<true/>
</dict>
</plist>
PLIST

# ---------- launcher ----------
cat > "$APP/Contents/MacOS/$APP_NAME" <<'LAUNCHER'
#!/bin/bash
# SheroTalker launcher: start the local server if needed, then open the page.
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
RES="$(cd "$HERE/../Resources" && pwd)"
DATA="$HOME/Library/Application Support/SheroTalker"
PY="$DATA/venv/bin/python"
PORT="${SHEROTALKER_PORT:-8520}"
URL="http://127.0.0.1:${PORT}"

alert() {
  osascript -e "display dialog \"$1\" with title \"SheroTalker\" buttons {\"OK\"} default button 1 with icon caution" >/dev/null 2>&1
}

if [ ! -x "$PY" ]; then
  alert "SheroTalker has not been set up yet.\n\nRun install.command in the project folder first."
  exit 1
fi

mkdir -p "$DATA/logs"

# already running: just open the page
if curl -s -m 2 -o /dev/null "${URL}/api/health"; then
  open "$URL"
  exit 0
fi

LOG="$DATA/logs/server.log"
printf "\n===== %s start =====\n" "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG"

export SHEROTALKER_PORT="$PORT"
export SHEROTALKER_NO_BROWSER=1
"$PY" "$RES/sherotalker.py" >> "$LOG" 2>&1 &
PID=$!

READY=0
for _ in $(seq 1 120); do
  if curl -s -m 1 -o /dev/null "${URL}/api/health"; then READY=1; break; fi
  if ! kill -0 "$PID" 2>/dev/null; then break; fi
  sleep 0.5
done

if [ "$READY" = "1" ]; then
  open "$URL"
else
  alert "SheroTalker failed to start.\n\nIf this is the first run, run install.command first.\n\nLog: $DATA/logs/server.log"
  exit 1
fi

wait "$PID"
LAUNCHER
chmod +x "$APP/Contents/MacOS/$APP_NAME"

# ---------- app resources ----------
cp sherotalker.py "$APP/Contents/Resources/"

# ---------- icon (optional) ----------
ICON_SRC=""
for f in assets/icon.png assets/AppIcon.png; do
  [ -f "$f" ] && ICON_SRC="$f" && break
done

if [ -n "$ICON_SRC" ] && command -v iconutil >/dev/null 2>&1; then
  TMP=$(mktemp -d)
  ICONSET="$TMP/AppIcon.iconset"
  mkdir -p "$ICONSET"
  for spec in "16:16x16" "32:16x16@2x" "32:32x32" "64:32x32@2x" \
              "128:128x128" "256:128x128@2x" "256:256x256" "512:256x256@2x" \
              "512:512x512" "1024:512x512@2x"; do
    px="${spec%%:*}"
    name="${spec##*:}"
    sips -z "$px" "$px" "$ICON_SRC" --out "$ICONSET/icon_$name.png" >/dev/null 2>&1
  done
  if iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" 2>/dev/null; then
    echo "  icon: $ICON_SRC"
  fi
  rm -rf "$TMP"
else
  echo "  icon: none (put a 1024x1024 PNG at assets/icon.png to add one)"
fi

# ---------- ad-hoc signature ----------
codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP" 2>/dev/null \
  && echo "  signed (ad-hoc)"

LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
[ -x "$LSREG" ] && "$LSREG" -f "$APP" >/dev/null 2>&1

echo "Done: $APP"
