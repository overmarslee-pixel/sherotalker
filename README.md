# SheroTalker

A local text-to-speech client for macOS. Paste text, get one MP3. No API keys, no uploads, no internet after setup.

Built on [Kokoro v1.1-zh](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) — an 82M parameter Chinese TTS model — running on CPU via ONNX Runtime.

[中文说明](README.zh-CN.md)

---

## What this is

SheroTalker is **not** a new TTS engine. It is the boring part wrapped up: a one-click installer, a sensible long-text pipeline, and a UI that does not get in the way.

The model does the talking. This project handles everything around it:

- **One-click setup.** Double-click `install.command`. It finds a Python 3.10+, builds a virtualenv, installs dependencies, downloads the 210MB model, self-tests by synthesizing a sentence, then builds `SheroTalker.app`. No terminal knowledge needed after that.
- **Long text that actually works.** Text is split on Chinese punctuation, synthesized sentence by sentence, and streamed into the MP3 encoder in 60-second chunks. A 30-minute read does not blow up memory or time out a browser request.
- **Real progress.** Synthesis runs as a background job. The page polls it and shows `12 / 60 sentences` with a progress bar, instead of a spinner that lies.
- **Nothing leaves the machine.** The Flask server binds `127.0.0.1` only. Model inference is local. After setup, disconnect the network and it still works.

## Requirements

- macOS 11 or newer (Apple Silicon or Intel)
- Python 3.10+ (3.12 tested)
- ~600MB disk: 210MB model, ~350MB virtualenv
- Network **once**, for setup only

## Install

```bash
git clone https://github.com/overmarslee-pixel/sherotalker.git
cd sherotalker
```

Then double-click `install.command`.

If macOS refuses to open it ("unidentified developer"), right-click → Open → Open.

Prefer the terminal:

```bash
chmod +x install.command build-app.sh
./install.command
```

When it finishes you get `SheroTalker.app` in the project folder. Drag it to `/Applications` if you like. The app and your data are independent — moving the `.app` never touches your history.

### If you move the app and double-clicking stops working

That is LaunchServices holding a stale path, not a broken program. Re-register it:

```bash
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f /Applications/SheroTalker.app
open /Applications/SheroTalker.app
```

## Use

1. Double-click `SheroTalker.app`. Your browser opens `http://127.0.0.1:8520`.
2. Paste text, or import a UTF-8 `.txt`.
3. Pick a voice, set the speed (0.70x – 1.40x), click **生成语音**.
4. Listen, then download the MP3.

Long documents become **one** MP3, not a folder of fragments.

## Voices

| Name | Model ID | Character |
|---|---|---|
| 叙述 (narrator) | `zf_079` | Lower register, steady. Best for long reads. |
| 明亮 (bright) | `zf_047` | Brighter, slightly quicker feel. |
| 柔和 (soft) | `zf_027` | Gentle, suits essays and prose. |
| 沉稳 (deep) | `zf_001` | Deep and even, documentary voiceover. |

These are synthesis voices shipped with the model — not clones of real people. Chinese (Mandarin) only.

## Where things live

```
~/Library/Application Support/SheroTalker/
├── models/     voice weights (210MB, re-downloaded by install.command)
├── venv/       python dependencies
├── history/    generated MP3s + index.json
└── logs/       server.log
```

The **打开文件夹** button in the history panel opens this directly.

## How it works

```
text
  → misaki (zh G2P)          hanzi → IPA phonemes, handles numbers and mixed script
  → Kokoro 82M (ONNX, fp16)  local CPU inference → float32 waveform @ 24kHz
  → lameenc                  streaming MP3 encode, 64kbps mono
  → history/<timestamp>.mp3
```

The web layer is Flask with a small async job queue: `POST /api/tts` returns a job id immediately, the page polls `/api/progress/<id>`, and the finished file is served from disk.

Two details worth knowing if you fork this:

- `kokoro-onnx` 0.6.x embeds the vocabulary in the ONNX file, so no separate `config.json` is needed. Older tutorials download one — that URL now 404s.
- `misaki`'s `ZHG2P` changed signature between 0.7 and 0.9: older versions take `version="1.1"` and return a `(phonemes, tokens)` tuple, newer ones take no arguments and return a string. The code handles both.

## Limitations

Being explicit so nobody is disappointed:

- **Mandarin only.** No Cantonese, no dialects, no other languages.
- **Four fixed voices.** No voice cloning, no reference audio.
- **No emotion control.** Speed only.
- **Single speaker.** Multi-character dialogue means generating separately and stitching.
- **MP3 only.** No WAV, no subtitle/timestamp export.
- **macOS only.** Nothing here is macOS-specific except `install.command` and `build-app.sh`; the Python side runs fine on Linux with a different launcher, but it is untested.

## License

Code: [MIT](LICENSE).

Upstream:

| Component | License |
|---|---|
| [Kokoro-82M-v1.1-zh](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) (model) | Apache 2.0 |
| [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) | MIT |
| [misaki](https://github.com/hexgrad/misaki) | Apache 2.0 |
| [onnxruntime](https://github.com/microsoft/onnxruntime) | MIT |
| [soundfile](https://github.com/bastibe/python-soundfile) | BSD 3-Clause |
| [flask](https://github.com/pallets/flask) | BSD 3-Clause |

Note: `phonemizer` (pulled in by kokoro-onnx, GPLv3+) and `lameenc` (LGPL-3.0) are runtime dependencies installed by pip, not distributed in this repository. Keep it that way — do not vendor a virtualenv or ship a PyInstaller binary, or the licensing story changes.

Voice model files are downloaded at setup time from the official kokoro-onnx release page, not bundled here.
