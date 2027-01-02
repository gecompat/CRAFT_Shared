from fractions import Fraction
import unittest

from craft_shared.media import SubtitleInterval, SubtitleTimelineError, subtitle_timeline


def stream(index, codec_type="subtitle", time_base="1/1000"):
    return {"index": index, "codec_type": codec_type, "time_base": time_base}


def packet(index, pts, duration):
    return {"stream_index": index, "pts": pts, "duration": duration}


class SubtitleTimelineTests(unittest.TestCase):
    def test_one_playback_origin_preserves_track_offsets(self):
        streams = [stream(0, "video"), stream(1, "audio"),
                   stream(7) | {"start_time": "3.375"}, stream(2) | {"start_time": "4.000"}]
        for origin in (0, 3):
            with self.subTest(origin=origin):
                media = {"format": {"start_time": f"{origin}.000000"}, "streams": streams}
                offset = origin * 1000
                result = subtitle_timeline(media, [packet(7, offset + 375, 500),
                                                   packet(2, offset + 1000, 250),
                                                   packet(7, offset + 1375, 500)])
                self.assertEqual(result.intervals, (SubtitleInterval(7, 375, 875),
                                                     SubtitleInterval(2, 1000, 1250),
                                                     SubtitleInterval(7, 1375, 1875)))
                self.assertEqual(result.unavailable_streams, ())
                self.assertEqual(result.omitted_packets, 0)

    def test_exact_fractions_and_negative_container_origin(self):
        media = {"format": {"start_time": "-0.010000"}, "streams": [stream(4, time_base="1/24")]}
        result = subtitle_timeline(media, [packet(4, 1, 1), packet(4, -1, 1)])
        self.assertEqual(result.intervals, (SubtitleInterval(4, Fraction(155, 3), Fraction(280, 3)),))
        self.assertEqual(result.omitted_packets, 1)

    def test_unavailable_stream_and_omissions_are_separate(self):
        media = {"format": {"start_time": "0"},
                 "streams": [stream(0, "audio"), stream(1, time_base="0/0"), stream(2)]}
        result = subtitle_timeline(media, [packet(0, 100, 25), packet(1, 100, 25), packet(2, 100, 25),
                                           packet(2, None, 25), packet(2, 100, 0), packet(True, 100, 25),
                                           packet(3, 100, 25), None])
        self.assertEqual(result.intervals, (SubtitleInterval(2, 100, 125),))
        self.assertEqual(result.unavailable_streams, (1,))
        self.assertEqual(result.omitted_packets, 5)

    def test_empty_valid_input(self):
        result = subtitle_timeline({"format": {"start_time": "0"}, "streams": [stream(0, "video")]}, [])
        self.assertEqual(result.intervals, ())
        self.assertEqual(result.unavailable_streams, ())
        self.assertEqual(result.omitted_packets, 0)

    def test_ambiguous_or_unusable_metadata_gets_safe_error(self):
        for media, category in (({"format": {}, "streams": []}, "unavailable_origin"),
                                ({"format": {"start_time": "local secret"}, "streams": []}, "unavailable_origin"),
                                ({"format": {"start_time": "0"}, "streams": [stream(1), stream(1, "audio")]},
                                 "invalid_stream_index"),
                                ({"format": {"start_time": "0"}, "streams": [stream(True)]},
                                 "invalid_stream_index"),
                                ({"format": {"start_time": "0"}, "streams": [{"index": 1}]},
                                 "unavailable_stream_type"),
                                ({"format": {"start_time": "0"}}, "invalid_probe")):
            with self.subTest(category=category), self.assertRaises(SubtitleTimelineError) as error:
                subtitle_timeline(media, [])
            self.assertEqual(error.exception.category, category)
            self.assertRegex(error.exception.reference, r"^[0-9a-f]{32}$")
            self.assertIn(error.exception.reference, str(error.exception))
            self.assertNotIn("local secret", str(error.exception))
