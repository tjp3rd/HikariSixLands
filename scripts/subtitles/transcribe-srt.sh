#!/bin/bash
# What it does: Wrapper: free local subtitle timing with faster-whisper (CPU int8). No plugin, no credits.
# Used by: Tsuzuri (video edit desk), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Free, local subtitle timing with faster-whisper (CPU int8). No plugin, no credits.
# Usage: scripts/subtitles/transcribe-srt.sh <audio-or-video> <out.srt> [--model small.en|medium.en] [--words] [--offset SEC] [--prompt TEXT] [--hotwords TEXT]
# Env:   WHISPER_MODEL overrides the default model (small.en).
set -euo pipefail
if [ $# -lt 2 ]; then
  echo "Usage: $0 <audio-or-video> <out.srt> [--model small.en|medium.en] [--words] [--offset SEC]" >&2
  exit 1
fi
exec python3 scripts/subtitles/transcribe_srt.py "$@"
