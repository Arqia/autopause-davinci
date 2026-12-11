"""Unit tests for the pure logic: timecode parsing, playback detector,
Spotify JSON parsing. Run: python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from daemon_studio import PlaybackDetector, parse_timecode_to_seconds  # noqa: E402
from spotify_control import parse_now_playing_json  # noqa: E402

POLL = 0.15


def feed_seq(detector, samples, start_t=0.0):
    """Feed samples at POLL intervals; return (events_with_index, end_t)."""
    events = []
    t = start_t
    for i, s in enumerate(samples):
        for ev in detector.feed(s, t):
            events.append((i, ev))
        t += POLL
    return events, t


class TestParseTimecode(unittest.TestCase):
    def test_standard(self):
        self.assertAlmostEqual(parse_timecode_to_seconds("01:02:03:12", 24), 3723.5)

    def test_drop_frame_semicolons(self):
        self.assertAlmostEqual(parse_timecode_to_seconds("01:00:00;00", 25), 3600.0)

    def test_bad_input(self):
        self.assertIsNone(parse_timecode_to_seconds(None))
        self.assertIsNone(parse_timecode_to_seconds("garbage"))
        self.assertIsNone(parse_timecode_to_seconds("01:02"))


class TestPlaybackDetector(unittest.TestCase):
    def test_play_then_stop(self):
        d = PlaybackDetector()
        events, t = feed_seq(d, [10.0, 10.0, 10.15, 10.30, 10.45, 10.45, 10.45])
        kinds = [ev for _, ev in events]
        self.assertEqual(kinds, ["play_start", "stop"])

    def test_seek_jump_ignored(self):
        d = PlaybackDetector()
        events, _ = feed_seq(d, [10.0, 25.0, 25.0, 25.0])
        self.assertEqual(events, [])

    def test_short_seek_single_move_not_playing(self):
        # One moving sample (1s step) then still: never confirmed as playback.
        d = PlaybackDetector()
        events, _ = feed_seq(d, [10.0, 11.0, 11.0, 11.0])
        self.assertEqual(events, [])

    def test_reverse_playback_counts(self):
        d = PlaybackDetector()
        events, _ = feed_seq(d, [10.0, 9.85, 9.70, 9.70, 9.70])
        kinds = [ev for _, ev in events]
        self.assertEqual(kinds, ["play_start", "stop"])

    def test_gap_during_playback_does_not_stop_then_resumes(self):
        # Play, one odd sample (seek while playing), continuous again:
        # must not emit stop; playback continues.
        d = PlaybackDetector()
        events, t = feed_seq(d, [10.0, 10.15, 10.30, 20.0, 20.15, 20.30])
        kinds = [ev for _, ev in events]
        self.assertEqual(kinds, ["play_start"])
        # Now really stop.
        events2, _ = feed_seq(d, [20.30, 20.30], start_t=t)
        self.assertEqual([ev for _, ev in events2], ["stop"])

    def test_none_sample_stops(self):
        d = PlaybackDetector()
        events, t = feed_seq(d, [10.0, 10.15, 10.30])
        self.assertEqual([ev for _, ev in events], ["play_start"])
        self.assertEqual(d.feed(None, t), ["stop"])
        # Already stopped: no duplicate stop events.
        self.assertEqual(d.feed(None, t + POLL), [])


class TestSpotifyJson(unittest.TestCase):
    def test_verified_shape_playing(self):
        text = ('{"currently_playing":{"description":"Future - Red Velvet",'
                '"uri":"spotify:track:x","is_playing":true}}')
        self.assertIs(parse_now_playing_json(text), True)

    def test_verified_shape_paused(self):
        text = '{"currently_playing":{"description":"x","is_playing":false}}'
        self.assertIs(parse_now_playing_json(text), False)

    def test_bad_input(self):
        self.assertIsNone(parse_now_playing_json("not json"))
        self.assertIsNone(parse_now_playing_json("{}"))


if __name__ == "__main__":
    unittest.main()
