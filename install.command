#!/bin/bash
# SheroTalker - first-time setup (macOS)
#
# Installs Python dependencies, downloads the voice model, self-tests,
# then builds SheroTalker.app next to this script.
#
# Requires network for this step only. After setup, everything runs offline.
set -u
cd "$(dirname "$0")" || exit 1

APP_NAME="SheroTalker"
DATA="$HOME/Library/Application Support/$APP_NAME"
PY="$DATA/venv/bin/python"
MODELS="$DATA/models"

ONNX_URL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.1-zh.fp16.onnx"
VOICES_URL="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.1-zh.bin"
ONNX_MIN=150000000
VOICES_MIN=50000000

line() { echo "------------------------------------------------------------"; }

line
echo "  $APP_NAME  -  first-time setup"
echo "  Dependencies and model are installed once, then it runs offline."
line
echo ""

# ---------- 1. locate Python 3.10+ ----------
find_python() {
  local c v p
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      v=$("$c" -c 'import sys;print(sys.version_info[0]*100+sys.version_info[1])' 2>/dev/null)
      if [ -n "${v:-}" ] && [ "$v" -ge 310 ]; then
        command -v "$c"; return 0
      fi
    fi
  done
  for p in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 \
           /usr/local/bin/python3.13 /usr/local/bin/python3.12 /usr/local/bin/python3.11 \
           "$HOME/.local/bin/python3.13" "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python3.11" \
           "$HOME/Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13" \
           "$HOME/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12" \
           "$HOME/Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11"; do
    if [ -x "$p" ]; then
      v=$("$p" -c 'import sys;print(sys.version_info[0]*100+sys.version_info[1])' 2>/dev/null)
      if [ -n "${v:-}" ] && [ "$v" -ge 310 ]; then
        echo "$p"; return 0
      fi
    fi
  done
  return 1
}

PYBIN="$(find_python)"
if [ -z "${PYBIN:-}" ]; then
  echo "Python 3.10 or newer was not found."
  echo ""
  echo "Install one of these, then run this script again:"
  echo "  - https://www.python.org/downloads/  (recommended, get 3.12)"
  echo "  - brew install python@3.12"
  echo ""
  read -r -p "Press Enter to exit..." _
  exit 1
fi
echo "Python: $PYBIN"
"$PYBIN" --version
echo ""

# ---------- 2. virtualenv ----------
mkdir -p "$DATA" "$MODELS" "$DATA/logs"
if [ -d "$DATA/venv" ]; then
  VENV_VER=$("$PY" -c 'import sys;print(sys.version_info[0]*100+sys.version_info[1])' 2>/dev/null)
  if [ -z "${VENV_VER:-}" ] || [ "$VENV_VER" -lt 310 ]; then
    echo "Existing virtualenv uses an incompatible Python, rebuilding..."
    rm -rf "$DATA/venv"
  fi
fi
if [ ! -x "$PY" ]; then
  echo "Creating virtualenv..."
  "$PYBIN" -m venv "$DATA/venv" || { echo "Failed to create virtualenv."; read -r -p "Press Enter to exit..." _; exit 1; }
fi
echo "Virtualenv: $DATA/venv"
echo ""

# ---------- 3. dependencies ----------
PIP="$DATA/venv/bin/pip"
echo "Installing dependencies (a few minutes on first run)..."
line
"$PIP" install --upgrade pip -q 2>/dev/null
if ! "$PIP" install -r requirements.txt; then
  echo ""
  echo "Retrying with a mirror..."
  if ! "$PIP" install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple; then
    echo ""
    echo "Dependency installation failed. Check your network and run this script again."
    read -r -p "Press Enter to exit..." _
    exit 1
  fi
fi
line
echo "Dependencies installed."
echo ""

# ---------- 4. model files ----------
download() {  # $1=url  $2=target  $3=min bytes
  local url="$1" out="$2" min="$3" sz
  if [ -f "$out" ]; then
    sz=$(stat -f%z "$out" 2>/dev/null || echo 0)
    if [ "$sz" -ge "$min" ]; then
      echo "  $(basename "$out") already present, skipped"
      return 0
    fi
  fi
  echo "  downloading $(basename "$out") ..."
  curl -L --fail --retry 3 --retry-delay 2 -C - -o "$out" "$url" || true
  sz=$(stat -f%z "$out" 2>/dev/null || echo 0)
  if [ "$sz" -lt "$min" ]; then
    echo "  incomplete, retrying ..."
    rm -f "$out"
    curl -L --fail --retry 3 --retry-delay 2 -o "$out" "$url" || true
    sz=$(stat -f%z "$out" 2>/dev/null || echo 0)
    if [ "$sz" -lt "$min" ]; then
      echo "  failed: $(basename "$out")"
      return 1
    fi
  fi
  echo "  done ($(du -h "$out" | cut -f1))"
}

echo "Fetching the voice model (~210MB, once)..."
line
MODEL_FAIL=0
if [ -d "./models" ] && [ -f "./models/kokoro-v1.1-zh.fp16.onnx" ]; then
  echo "  found local models/, copying"
  cp -f ./models/* "$MODELS"/ 2>/dev/null
fi
download "$ONNX_URL" "$MODELS/kokoro-v1.1-zh.fp16.onnx" "$ONNX_MIN" || MODEL_FAIL=1
download "$VOICES_URL" "$MODELS/voices-v1.1-zh.bin" "$VOICES_MIN" || MODEL_FAIL=1
line
if [ "$MODEL_FAIL" -ne 0 ]; then
  echo "Model download failed."
  echo ""
  echo "Run this script again later (finished files are skipped), or place"
  echo "kokoro-v1.1-zh.fp16.onnx and voices-v1.1-zh.bin into:"
  echo "  $MODELS"
  echo ""
  read -r -p "Press Enter to exit..." _
  exit 1
fi
echo "Model ready."
echo ""

# ---------- 5. self-test ----------
echo "Self-test: loading the model and synthesizing one sentence..."
line
"$PY" - "$MODELS" <<'PYEOF'
import sys, pathlib
models = pathlib.Path(sys.argv[1])

for m in ("flask", "kokoro_onnx", "misaki", "soundfile", "lameenc", "onnxruntime"):
    __import__(m)
print("  [1/3] dependencies OK")

from misaki import zh as zh_g2p
from kokoro_onnx import Kokoro

try:
    g2p = zh_g2p.ZHG2P(version="1.1")
except TypeError:
    g2p = zh_g2p.ZHG2P()
print("  [2/3] Chinese G2P ready")

kokoro = Kokoro(
    str(models / "kokoro-v1.1-zh.fp16.onnx"),
    str(models / "voices-v1.1-zh.bin"),
)
print("  [3/3] model loaded")

available = list(kokoro.voices.keys()) if hasattr(kokoro.voices, "keys") else []
wanted = {"zf_079": "narrator", "zf_047": "bright", "zf_027": "soft", "zf_001": "deep"}
missing = [f"{k}({v})" for k, v in wanted.items() if available and k not in available]
if missing:
    print("  WARNING: voices missing from model ->", ", ".join(missing))
else:
    print("  all 4 voices available")

out = g2p("你好，这是本地语音合成测试。")
phonemes = out[0] if isinstance(out, (tuple, list)) else out
samples, sr = kokoro.create(phonemes, voice="zf_079", speed=1.0, is_phonemes=True)
print(f"  synthesis OK: {len(samples)/sr:.1f}s of audio at {sr}Hz")
PYEOF
SELFTEST=$?
line
if [ "$SELFTEST" -ne 0 ]; then
  echo "Self-test failed. The error above explains why."
  echo ""
  read -r -p "Press Enter to exit..." _
  exit 1
fi

# ---------- 6. build the .app ----------
echo ""
if [ -x "./build-app.sh" ]; then
  echo "Building $APP_NAME.app ..."
  line
  ./build-app.sh || echo "App build failed, but you can still run: $PY sherotalker.py"
  line
fi

echo ""
line
echo "  Setup complete"
echo ""
echo "  Launch:  $APP_NAME.app  (drag it into /Applications if you like)"
echo "  Data:    $DATA"
line
echo ""
read -r -p "Press Enter to close this window..." _
