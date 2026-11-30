#!/usr/bin/env bash
# Rebuild the Pramaan demo video end to end:  ./demo/build.sh
# Needs: ffmpeg/ffprobe, Google Chrome (Playwright drives it via channel="chrome"), network for edge-tts
# (falls back to macOS `say` if edge-tts is unreachable). Output: demo/pramaan_demo.mp4 + .srt + script.md
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then python3 -m venv .venv; fi
.venv/bin/pip install -q -r requirements-dev.txt -r demo/requirements.txt

# tts → timeline → audio → live app demo (S5) → animated scenes → subtitles → assemble → review
.venv/bin/python demo/pipeline.py tts timeline audio demo scenes subs assemble review
echo "✔ demo/pramaan_demo.mp4"
