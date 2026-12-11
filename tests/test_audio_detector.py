"""Unit tests for the free-edition audio activity detector + meter shape.
Run: python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio_meter import AudioMeter  # noqa: E402
from daemon_free import AudioActivityDetector  # noqa: E402


class TestAudioActivityDetector(unittest.TestCase):
    def test_start_after_two_active_samples(self):
        d = AudioActivityDetector()
        self.assertEqual(d.feed_peak(0.5), [])
        self.assertEqual(d.feed_peak(0.5), ["audio_start"])
        self.assertEqual(d.feed_peak(0.5), [])

    def test_stop_after_two_quiet_samples(self):
        d = AudioActivityDetector()
        d.feed_peak(0.5)
        d.feed_peak(0.5)
        self.assertEqual(d.feed_peak(0.0), [])
        self.assertEqual(d.feed_peak(0.0), ["audio_stop"])
        self.assertEqual(d.feed_peak(0.0), [])

    def test_below_threshold_is_quiet(self):
        d = AudioActivityDetector()
        self.assertEqual(d.feed_peak(0.005), [])
        self.assertEqual(d.feed_peak(0.005), [])

    def test_no_session_counts_as_quiet(self):
        d = AudioActivityDetector()
        d.feed_peak(0.5)
        self.assertEqual(d.feed_peak(0.5), ["audio_start"])
        self.assertEqual(d.feed_peak(None), [])
        self.assertEqual(d.feed_peak(None), ["audio_stop"])

    def test_single_blip_ignored(self):
        d = AudioActivityDetector()
        self.assertEqual(d.feed_peak(0.9), [])
        self.assertEqual(d.feed_peak(0.0), [])
        self.assertEqual(d.feed_peak(0.9), [])
        self.assertEqual(d.feed_peak(0.0), [])


class TestAudioMeterShape(unittest.TestCase):
    def test_snapshot_shape(self):
        meter = AudioMeter()
        try:
            sessions = meter.snapshot()
        finally:
            meter.close()
        self.assertIsInstance(sessions, list)
        for s in sessions:
            self.assertGreaterEqual(s.peak, 0.0)
            self.assertLessEqual(s.peak, 1.0001)

    def test_resolve_peak_shape(self):
        meter = AudioMeter()
        try:
            found, peak = meter.resolve_peak()
        finally:
            meter.close()
        self.assertIsInstance(found, bool)
        self.assertGreaterEqual(peak, 0.0)


if __name__ == "__main__":
    unittest.main()
