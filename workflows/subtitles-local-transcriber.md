<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Subtitle timing with the local transcriber (for the Video Edit Desk, Tsuzuri)

**Set up:** 2026-12-07, about 4:40 PM ET, by the executor for LOO, The Coordinator - Orin.
**LEO's approval (4:36 PM ET):** asked whether a free transcriber could be installed on the box for subtitle timing, LEO answered "number 2 is yes please do that".
**Cost:** $0. It runs locally on the CPU. It uses no plugin and no credits, so it needs no spend-ledger row. It does use bot time.

## What is installed

| Item | Path | Notes |
|---|---|---|
| Python environment | `scripts/subtitles/whisper-venv/` | faster-whisper 1.2.1, CTranslate2 4.9.2. It was already on the box (created 4:19 PM ET today, probably by another agent), so nothing was reinstalled. |
| Models | `<model cache> and `...-medium.en` | Already downloaded. small.en is the default; medium.en is slower but better on names. |
| Wrapper | `scripts/subtitles/transcribe-srt.sh` | Calls the Python helper below. |
| Python helper | `scripts/subtitles/transcribe_srt.py` | Decodes audio with the system ffmpeg (see "Known issue"). |

**Known issue:** the environment has PyAV 19, which rejects an option that faster-whisper 1.2.1 passes (`metadata_errors`). The helper works around this by decoding the audio with ffmpeg to 16 kHz mono, so no package was changed. If someone upgrades or downgrades PyAV, the workaround still works.

## Usage

```
scripts/subtitles/transcribe-srt.sh <audio-or-video> <out.srt> [options]

  --model small.en|medium.en   default small.en (or set WHISPER_MODEL)
  --words                      one subtitle cue per word instead of per sentence
  --offset SEC                 add SEC to every time, e.g. a section clip's start in the full cut
  --prompt "TEXT"              hint with the correct spelling or the known script line
  --hotwords "Olaris Madeline" words to favour
```

Each run writes three files next to the SRT:
- `<out>.srt`: the subtitles (segment-level, or word-level with `--words`).
- `<out>.words.tsv`: every word with start, end and a probability. Use it to fine-tune cue times.
- `<out>.json`: the full result.

## Burn in or attach the subtitles (ffmpeg, free)

```
# Burn into the picture (permanent):
ffmpeg -i in.mp4 -vf "subtitles=out.srt:force_style='FontSize=18,Alignment=2,MarginV=30'" -c:a copy out-burned.mp4
# Or keep a separate subtitle track / file: X accepts sidecar SRT/VTT up to 1 MB (export specs v1).
```

## Test results (2026-12-07, 4:38-4:40 PM ET)

Test clip: `generator-runs/2026-12-07-imagine-take/2026-12-07-rollE-FINAL.mp4` (15.04 s, with audio). Line in canon: **"Olaris... this place... it's so beautiful."**

| Run | Model | Text produced | Cue time |
|---|---|---|---|
| Default | small.en | "Oh, Laris, this place is so beautiful." | 8.24-10.58 s |
| Larger model | medium.en | "Oh, Laris, this place, it's so beautiful." | 8.24-10.70 s |
| With the script line as `--prompt` | small.en | "This place... it's so beautiful." (dropped the name) | 8.24-10.60 s |
| **With the script line as `--prompt`** | **medium.en** | **"Olaris... this place... it's so beautiful."** (exact) | **8.24-10.68 s** |
| LEO's audio splice | small.en | "Olairus, this place, it's so beautiful." | 7.41-11.69 s |

- **Timing:** the word timings put the line at about 8.24 s to 10.6-10.7 s. ffmpeg silencedetect (-35 dB) shows sound from 8.46 s to 10.87 s. The transcriber starts about 0.2 s earlier than silence detection, which is normal.
- **Spelling:** both models mishear the invented name "Olaris" ("Oh, Laris", "Olairus") unless medium.en gets the script line as a prompt.
- **Burn-in check:** `video-edit/subtitles-test/2026-12-07-rollE-FINAL.burnin-9.5s.png` shows the correct line burned in at 9.5 s.
- **Speed:** about 2 s per 15 s clip with small.en, about 6-8 s with medium.en (CPU, 8 cores).

## Rules for Tsuzuri

1. **Use medium.en with the known script line as `--prompt`** when the line is known. Otherwise start with small.en and check the text.
2. **Always proofread the text against the script.** Automatic transcripts misspell names and can drop words.
3. **Check timing against silence detection** (`ffmpeg -i in.mp4 -af silencedetect=noise=-35dB:d=0.2 -f null -`) when a cue looks early or late.
4. Save subtitle files as `video-edit/subtitles/YYYY-MM-DD-<variant>.srt`, one per video variant (LEO  automatic subtitles across all video variants). QC is by the Music Video & Edit Reviewer (Cadence).
5. Don't overwrite source video. Burn-ins are new dated files.
