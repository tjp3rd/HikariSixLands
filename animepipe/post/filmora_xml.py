"""FCP7 XML (xmeml) writer for Send to Filmora portable timelines.

Extends the ideas of the research script that writes FCP7 XML with absolute
Linux paths, one video track and a .mov reference (PLAN-v3 section 4.11,
"Starting point"): this writer uses bundle-relative paths with forward slashes,
one video track plus master-audio tracks, and MP4 media.

PLAN-v3 section 4.11: "default to FCP7 XML with the .xml extension"; the
timeline is "constant 24 fps (timebase 24, ntsc FALSE)"; "No delivered timeline
contains Linux paths."
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from xml.etree import ElementTree
from xml.sax.saxutils import escape, quoteattr

from animepipe.post.filmora_verify import FilmoraBundleError, check_relative_path

FPS = 24  # constant 24 fps (timebase 24, ntsc FALSE), PLAN-v3 section 4.11


def _rate() -> str:
    return f"<rate><timebase>{FPS}</timebase><ntsc>FALSE</ntsc></rate>"


def _file_video(file_id: str, rel: str, frames: int, width: int, height: int) -> str:
    return (
        f"<file id={quoteattr(file_id)}><name>{escape(rel.rsplit('/', 1)[-1])}</name>"
        f"<pathurl>{escape(rel)}</pathurl>{_rate()}<duration>{frames}</duration>"
        f"<media><video><samplecharacteristics><width>{width}</width><height>{height}</height>"
        f"</samplecharacteristics></video></media></file>"
    )


def _file_audio(file_id: str, rel: str, frames: int, channels: int, sample_rate: int) -> str:
    return (
        f"<file id={quoteattr(file_id)}><name>{escape(rel.rsplit('/', 1)[-1])}</name>"
        f"<pathurl>{escape(rel)}</pathurl>{_rate()}<duration>{frames}</duration>"
        f"<media><audio><samplecharacteristics><depth>16</depth><samplerate>{sample_rate}</samplerate>"
        f"</samplecharacteristics><channelcount>{channels}</channelcount></audio></media></file>"
    )


def build_fcp7_xml(
    *,
    sequence_name: str,
    cuts: Sequence[dict[str, Any]],
    width: int,
    height: int,
    total_frames: int,
    audio_tracks: Sequence[dict[str, Any]],
) -> str:
    """Return the portable FCP7 XML text.

    ``cuts``: dicts with ``cut_id``, ``file`` (bundle-relative), ``file_frames``,
    ``source_in_frame``, ``record_start_frame``, ``record_end_frame``.
    ``audio_tracks``: dicts with ``track_id``, ``file``, ``channels``, ``sample_rate_hz``,
    ``enabled`` (bool). A disabled track carries ``<enabled>FALSE</enabled>`` so a second
    master travels in the timeline without doubling the audio (OPEN: whether Filmora
    honours a disabled track on import is unverified).
    """
    video_items: list[str] = []
    file_ids: dict[str, str] = {}
    cursor = 0
    for i, cut in enumerate(cuts):
        rel = check_relative_path(cut["file"], f"cuts[{i}].file")
        start, end = int(cut["record_start_frame"]), int(cut["record_end_frame"])
        src_in = int(cut["source_in_frame"])
        if start != cursor:
            raise FilmoraBundleError(f"cuts[{i}]: gap or overlap on the video track at frame {start}")
        if end <= start:
            raise FilmoraBundleError(f"cuts[{i}]: empty cut")
        n = end - start
        if src_in + n > int(cut["file_frames"]):
            raise FilmoraBundleError(f"cuts[{i}]: source is too short for its in and out points")
        if rel in file_ids:
            file_xml = f"<file id={quoteattr(file_ids[rel])}/>"
        else:
            file_ids[rel] = f"file_v{len(file_ids) + 1}"
            file_xml = _file_video(file_ids[rel], rel, int(cut["file_frames"]), width, height)
        video_items.append(
            f'      <clipitem id={quoteattr("clip_" + str(i))}>'
            f"<name>{escape(str(cut['cut_id']))}</name><enabled>TRUE</enabled>"
            f"<duration>{int(cut['file_frames'])}</duration>{_rate()}"
            f"<start>{start}</start><end>{end}</end><in>{src_in}</in><out>{src_in + n}</out>"
            f"{file_xml}</clipitem>"
        )
        cursor = end
    if cursor != total_frames:
        raise FilmoraBundleError(f"video track ends at frame {cursor}, timeline has {total_frames}")

    audio_xml: list[str] = []
    for j, track in enumerate(audio_tracks):
        rel = check_relative_path(track["file"], f"audio_tracks[{j}].file")
        channels = int(track["channels"])
        file_xml = _file_audio(f"file_a{j + 1}", rel, total_frames, channels, int(track["sample_rate_hz"]))
        enabled = "TRUE" if track.get("enabled", True) else "FALSE"
        for c in range(1, channels + 1):
            audio_xml.append(
                f"    <track><clipitem id={quoteattr(str(track['track_id']) + '_ch' + str(c))}>"
                f"<name>{escape(rel.rsplit('/', 1)[-1])}</name><enabled>{enabled}</enabled>"
                f"<duration>{total_frames}</duration>{_rate()}"
                f"<start>0</start><end>{total_frames}</end><in>0</in><out>{total_frames}</out>"
                + (file_xml if c == 1 else f'<file id={quoteattr("file_a" + str(j + 1))}/>')
                + f"<sourcetrack><mediatype>audio</mediatype><trackindex>{c}</trackindex></sourcetrack>"
                f"</clipitem></track>"
            )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">\n'
        f"  <sequence><name>{escape(sequence_name)}</name><duration>{total_frames}</duration>{_rate()}\n"
        "  <media>\n"
        f"    <video><format><samplecharacteristics>{_rate()}<width>{width}</width><height>{height}</height>"
        "<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>\n"
        "    <track>\n" + "\n".join(video_items) + "\n    </track></video>\n"
        "    <audio>\n" + "\n".join(audio_xml) + "\n    </audio>\n"
        "  </media>\n  </sequence>\n</xmeml>\n"
    )
    parse_fcp7_xml(xml)
    return xml


def parse_fcp7_xml(text: str) -> dict[str, Any]:
    """Parse the XML and return timeline facts used by checks and tests."""
    root = ElementTree.fromstring(text)
    if root.tag != "xmeml":
        raise FilmoraBundleError("not an xmeml document")
    seq = root.find("sequence")
    if seq is None:
        raise FilmoraBundleError("xmeml has no sequence")
    rate = seq.find("rate")
    clips = []
    for item in seq.findall("media/video/track/clipitem"):
        clips.append({k: int(item.findtext(k, "-1")) for k in ("start", "end", "in", "out")})
    audio_tracks = []
    for tr in seq.findall("media/audio/track"):
        item = tr.find("clipitem")
        audio_tracks.append({
            "enabled": item.findtext("enabled") if item is not None else None,
            "name": item.findtext("name") if item is not None else None,
        })
    return {
        "duration": int(seq.findtext("duration", "-1")),
        "timebase": int(rate.findtext("timebase", "-1")) if rate is not None else None,
        "ntsc": rate.findtext("ntsc") if rate is not None else None,
        "video_track_count": len(seq.findall("media/video/track")),
        "video_clips": clips,
        "audio_tracks": audio_tracks,
        "pathurls": [(e.text or "") for e in root.iter("pathurl")],
    }


__all__ = ["FPS", "build_fcp7_xml", "parse_fcp7_xml"]
