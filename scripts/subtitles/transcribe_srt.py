#!python3
# What it does: Transcribes audio/video to SRT plus word-level TSV and JSON with faster-whisper; decodes audio via ffmpeg to avoid a PyAV mismatch.
# Used by: Tsuzuri, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
"""Transcribe an audio/video file to SRT with faster-whisper (CPU, int8). Free, local, no plugin.
Usage: transcribe_srt.py <input> <out.srt> [--model small.en] [--words] [--offset SEC] [--language en]
Also writes <out>.words.tsv (word-level timing) and <out>.json next to the SRT."""
import argparse, json, os, sys, time

def load_audio(path):
    """Decode with the system ffmpeg to 16 kHz mono float32. Avoids a PyAV version mismatch
    (av 19 rejects faster-whisper 1.2.1's metadata_errors argument)."""
    import subprocess
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    raw = subprocess.run(cmd, check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, dtype=np.float32)


def ts(sec):
    if sec < 0: sec = 0.0
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("out")
    ap.add_argument("--model", default=os.environ.get("WHISPER_MODEL", "small.en"))
    ap.add_argument("--words", action="store_true", help="one subtitle per word instead of per segment")
    ap.add_argument("--offset", type=float, default=0.0, help="add SEC to every time (e.g. a section clip's start in the full cut)")
    ap.add_argument("--language", default="en")
    ap.add_argument("--prompt", default=None,
                    help="hint text with the correct spelling of names or the known script line, e.g. 'Olaris... this place... it's so beautiful.'")
    ap.add_argument("--hotwords", default=None, help="words to favour, e.g. 'Olaris Madeline'")
    a = ap.parse_args()
    if not os.path.isfile(a.input):
        sys.exit(f"input not found: {a.input}")
    from faster_whisper import WhisperModel
    t0 = time.time()
    model = WhisperModel(a.model, device="cpu", compute_type="int8")
    audio = load_audio(a.input)
    segs, info = model.transcribe(audio, language=a.language, word_timestamps=True,
                                  vad_filter=True, beam_size=5,
                                  initial_prompt=a.prompt, hotwords=a.hotwords)
    segments = []
    for s in segs:
        words = [{"start": w.start + a.offset, "end": w.end + a.offset,
                  "word": w.word.strip(), "p": round(w.probability, 3)} for w in (s.words or [])]
        segments.append({"start": s.start + a.offset, "end": s.end + a.offset,
                         "text": s.text.strip(), "words": words})
    base = a.out[:-4] if a.out.lower().endswith(".srt") else a.out
    out_srt = base + ".srt"
    cues = []
    if a.words:
        for s in segments:
            for w in s["words"]:
                cues.append((w["start"], w["end"], w["word"]))
    else:
        for s in segments:
            cues.append((s["start"], s["end"], s["text"]))
    with open(out_srt, "w", encoding="utf-8") as f:
        for i, (st, en, tx) in enumerate(cues, 1):
            f.write(f"{i}\n{ts(st)} --> {ts(en)}\n{tx}\n\n")
    with open(base + ".words.tsv", "w", encoding="utf-8") as f:
        f.write("start\tend\tword\tprobability\n")
        for s in segments:
            for w in s["words"]:
                f.write(f"{w['start']:.3f}\t{w['end']:.3f}\t{w['word']}\t{w['p']}\n")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"model": a.model, "src": a.input, "language": info.language,
                   "offset": a.offset, "segments": segments}, f, indent=1)
    print(f"model={a.model} cues={len(cues)} elapsed={time.time()-t0:.1f}s")
    print(f"srt:   {out_srt}")
    print(f"words: {base}.words.tsv")
    print(f"json:  {base}.json")

if __name__ == "__main__":
    main()
