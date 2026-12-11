"""Unit tests for the scrub-gesture detector and monitor suppression.
Run: python -m unittest discover -s tests -v
"""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from daemon_free import AudioMonitor  # noqa: E402
from daemon_free import StatusHolder  # noqa: E402
from scrub_detector import ScrubGestureDetector  # noqa: E402


class TestScrubGesture(unittest.TestCase):
    def test_small_click_is_not_scrubbing(self):
        d = ScrubGestureDetector()
        d.process_event("down", 500, 800, True, 0.0)
        d.process_event("move", 505, 800, False, 0.1)
        d.process_event("up", 505, 800, False, 0.2)
        self.assertFalse(d.is_active(0.2))
        self.assertFalse(d.is_active(1.0))

    def test_horizontal_drag_in_resolve_is_scrubbing_with_linger(self):
        d = ScrubGestureDetector()
        d.process_event("down", 500, 800, True, 0.0)
        self.assertFalse(d.is_active(0.0))
        d.process_event("move", 540, 800, False, 0.1)
        self.assertTrue(d.is_active(0.1))
        d.process_event("up", 540, 800, False, 0.5)
        # Linger window after release.
        self.assertTrue(d.is_active(0.5 + 0.59))
        self.assertFalse(d.is_active(0.5 + 0.61))

    def test_drag_outside_resolve_ignored(self):
        d = ScrubGestureDetector()
        d.process_event("down", 500, 800, False, 0.0)
        d.process_event("move", 700, 800, False, 0.1)
        self.assertFalse(d.is_active(0.1))

    def test_move_without_button_ignored(self):
        d = ScrubGestureDetector()
        d.process_event("move", 900, 800, True, 0.0)
        self.assertFalse(d.is_active(0.0))

    def test_wheel_in_resolve_is_scrub_moment(self):
        d = ScrubGestureDetector()
        d.process_event("wheel", 500, 800, True, 1.0)
        self.assertTrue(d.is_active(1.0))
        self.assertTrue(d.is_active(1.59))
        self.assertFalse(d.is_active(1.61))

    def test_wheel_outside_resolve_ignored(self):
        d = ScrubGestureDetector()
        d.process_event("wheel", 500, 800, False, 1.0)
        self.assertFalse(d.is_active(1.0))


class TestPollingUpdate(unittest.TestCase):
    def test_sampled_drag_lifecycle(self):
        d = ScrubGestureDetector()
        # Button up, no gesture.
        d.update_sample(True, False, 500, 0.0)
        self.assertFalse(d.is_active(0.0))
        # Press inside Resolve, small movement across polls: not yet scrub.
        d.update_sample(True, True, 500, 0.15)
        d.update_sample(True, True, 510, 0.30)
        self.assertFalse(d.is_active(0.30))
        # Continued movement crosses threshold.
        d.update_sample(True, True, 560, 0.45)
        self.assertTrue(d.is_active(0.45))
        # Release: linger then inactive.
        d.update_sample(True, False, 560, 0.60)
        self.assertTrue(d.is_active(0.60))
        self.assertFalse(d.is_active(0.60 + 0.61))

    def test_press_outside_resolve_never_scrubs(self):
        d = ScrubGestureDetector()
        d.update_sample(False, True, 500, 0.0)
        d.update_sample(False, True, 700, 0.15)
        self.assertFalse(d.is_active(0.15))

    def test_poll_now_returns_bool(self):
        d = ScrubGestureDetector()
        self.assertIsInstance(d.poll_now(), bool)


class _FakeScrub:
    def __init__(self):
        self.active = False

    def is_active(self, now=None):
        return self.active

    def poll_now(self, now=None):
        return self.active


class _FakeSpotify:
    def __init__(self):
        self.calls = []
        self.playing = True

    def is_playing(self):
        return self.playing

    def pause(self):
        self.calls.append("pause")
        self.playing = False
        return True

    def resume(self):
        self.calls.append("resume")
        self.playing = True
        return True


class TestMonitorSuppression(unittest.TestCase):
    def _monitor(self, scrub):
        fake = _FakeSpotify()
        mon = AudioMonitor(fake, object(), threading.Event(), StatusHolder(),
                           scrub_detector=scrub)
        return mon, fake

    def test_audio_during_scrub_does_not_pause(self):
        scrub = _FakeScrub()
        scrub.active = True
        mon, fake = self._monitor(scrub)
        for i in range(4):
            mon._process_peak(True, 0.5, float(i))
        self.assertEqual(fake.calls, [])
        self.assertFalse(mon.detector.active)

    def test_audio_after_scrub_pauses(self):
        scrub = _FakeScrub()
        scrub.active = True
        mon, fake = self._monitor(scrub)
        mon._process_peak(True, 0.5, 0.0)
        scrub.active = False
        mon._process_peak(True, 0.5, 0.15)
        mon._process_peak(True, 0.5, 0.30)
        self.assertEqual(fake.calls, ["pause"])

    def test_scrub_after_pause_resumes(self):
        scrub = _FakeScrub()
        mon, fake = self._monitor(scrub)
        # Normal playback pauses Spotify.
        mon._process_peak(True, 0.5, 0.0)
        mon._process_peak(True, 0.5, 0.15)
        self.assertEqual(fake.calls, ["pause"])
        # User grabs the playhead: scrub audio must not keep it paused.
        scrub.active = True
        mon._process_peak(True, 0.5, 0.30)
        mon._process_peak(True, 0.5, 0.45)
        self.assertEqual(fake.calls, ["pause", "resume"])


if __name__ == "__main__":
    unittest.main()
