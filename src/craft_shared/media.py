"""Convert authorized probe timestamps to a shared playback timeline."""

from dataclasses import dataclass
from fractions import Fraction
import re
from uuid import uuid4


_SECONDS = re.compile(r"[+-]?[0-9]{1,20}(?:\.[0-9]{1,20})?")
_TIME_BASE = re.compile(r"[0-9]{1,20}/[0-9]{1,20}")


class SubtitleTimelineError(ValueError):
    """The probe did not establish an unambiguous playback timeline."""

    component = "media"
    operation = "subtitle_timeline"

    def __init__(self, category):
        self.category = category
        self.reference = uuid4().hex
        super().__init__("Subtitle playback times could not be established. "
                         "Probe the authorized source again. "
                         f"Reference {self.reference}.")


@dataclass(frozen=True)
class SubtitleInterval:
    """One packet interval on the container playback axis, in milliseconds."""

    stream: int
    start_ms: Fraction
    end_ms: Fraction


@dataclass(frozen=True)
class SubtitleTimeline:
    """Intervals in packet order, with unusable tracks and packets accounted for."""

    intervals: tuple[SubtitleInterval, ...]
    unavailable_streams: tuple[int, ...]
    omitted_packets: int


def subtitle_timeline(media, packets) -> SubtitleTimeline:
    """Project ffprobe JSON packet times using the format start as time zero."""
    if not isinstance(media, dict) or not isinstance(packets, list):
        raise SubtitleTimelineError("invalid_probe")
    container, streams = media.get("format"), media.get("streams")
    if not isinstance(container, dict) or not isinstance(streams, list):
        raise SubtitleTimelineError("invalid_probe")
    start = container.get("start_time")
    if not isinstance(start, str) or not _SECONDS.fullmatch(start):
        raise SubtitleTimelineError("unavailable_origin")
    origin = Fraction(start)

    seen = set()
    time_bases = {}
    unavailable = []
    for stream in streams:
        index = stream.get("index") if isinstance(stream, dict) else None
        if type(index) is not int or index < 0 or index in seen:
            raise SubtitleTimelineError("invalid_stream_index")
        seen.add(index)
        kind = stream.get("codec_type")
        if not isinstance(kind, str) or not kind:
            raise SubtitleTimelineError("unavailable_stream_type")
        if kind != "subtitle":
            continue
        base = stream.get("time_base")
        if isinstance(base, str) and _TIME_BASE.fullmatch(base):
            numerator, denominator = map(int, base.split("/"))
            if numerator > 0 and denominator > 0:
                time_bases[index] = Fraction(numerator, denominator)
                continue
        unavailable.append(index)

    intervals = []
    omitted = 0
    for packet in packets:
        index = packet.get("stream_index") if isinstance(packet, dict) else None
        if type(index) is not int or index not in seen:
            omitted += 1
            continue
        if index not in time_bases:
            continue
        pts, duration = packet.get("pts"), packet.get("duration")
        if type(pts) is not int or type(duration) is not int or duration <= 0:
            omitted += 1
            continue
        unit = time_bases[index]
        start_ms = (pts * unit - origin) * 1000
        if start_ms < 0:
            omitted += 1
            continue
        intervals.append(SubtitleInterval(index, start_ms, start_ms + duration * unit * 1000))
    return SubtitleTimeline(tuple(intervals), tuple(unavailable), omitted)
