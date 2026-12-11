"""AutoPause Spotify daemon (free edition, no Resolve API).

Detection: WASAPI per-process audio metering (see audio_meter.py). While
Resolve.exe is actually producing audio output, Spotify is paused; when the
audio stops for RESUME_DELAY seconds, Spotify is resumed -- but only if this
daemon was the one that paused it.

Known limitations of the audio signal (accepted in design):
  - Playback with no audible output (silent timeline section, muted tracks,
    video-only preview) does not trigger a pause.
  - Mouse-drag scrubbing is detected (scrub_detector) and suppressed, but
    scrubbing by other means (keyboard shuttle/stepping) still produces
    audio and therefore triggers.
  - Quiet passages longer than RESUME_DELAY resume Spotify mid-playback.

Lifecycle: launched manually (run_autopause.bat), tray icon is the control.
Waits idle until a Resolve.exe audio session exists; exits (resuming Spotify
first if needed) when Resolve closes after having been seen, or on Stop.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

from audio_meter import AudioMeter, AudioMeterError
from daemon_studio import (
    PID_FILE,
    STOP_FILE,
    StatusHolder,
    TrayIcon,
    _pid_alive,
    _setup_logging,
)
from scrub_detector import ScrubGestureDetector
from spotify_control import SpotifyController

log = logging.getLogger("autopause.free")

POLL_INTERVAL = 0.15
RESUME_DELAY = 0.0  # trial: no added delay (detector confirmation still takes ~0.3s)
ACTIVE_PEAK_THRESHOLD = 0.01
GONE_CONFIRM_POLLS = 10  # ~1.5s of no Resolve session before treating it as closed


class AudioActivityDetector:
    """Boolean activity samples -> 'audio_start' / 'audio_stop' events.

    Confirmed after CONFIRM_ACTIVE consecutive active samples and stopped
    after CONFIRM_INACTIVE consecutive inactive ones, so single blips and
    single quiet samples do not flap Spotify.
    """

    CONFIRM_ACTIVE = 2
    CONFIRM_INACTIVE = 2

    def __init__(self, threshold: float = ACTIVE_PEAK_THRESHOLD):
        self.threshold = threshold
        self.active = False
        self._active_run = 0
        self._inactive_run = 0

    def feed_peak(self, peak):
        """peak: float, or None when no Resolve audio session exists."""
        is_active = peak is not None and peak >= self.threshold
        if self.active:
            if is_active:
                self._inactive_run = 0
                return []
            self._inactive_run += 1
            if self._inactive_run >= self.CONFIRM_INACTIVE:
                self.active = False
                self._inactive_run = 0
                self._active_run = 0
                return ["audio_stop"]
            return []
        if is_active:
            self._active_run += 1
            if self._active_run >= self.CONFIRM_ACTIVE:
                self.active = True
                self._active_run = 0
                return ["audio_start"]
        else:
            self._active_run = 0
        return []


class AudioMonitor(threading.Thread):
    def __init__(self, spotify: SpotifyController, meter: AudioMeter,
                 shutdown: threading.Event, status: StatusHolder,
                 scrub_detector=None):
        super().__init__(name="audio-monitor", daemon=True)
        self.spotify = spotify
        self.meter = meter
        self.shutdown = shutdown
        self.status = status
        self.scrub_detector = scrub_detector
        self.detector = AudioActivityDetector()
        self.we_paused = False
        self.resume_deadline = None
        self._seen_resolve = False
        self._gone_run = 0
        self._fail_streak = 0
        self._scrub_suppressed = False

    # -- Spotify actions (same conditional semantics as the Studio daemon) --

    def _on_audio_start(self):
        self.resume_deadline = None
        state = self.spotify.is_playing()
        if state is True:
            if self.spotify.pause():
                self.we_paused = True
                self.status.set("Resolve audio - Spotify paused by AutoPause")
                log.info("Resolve audio started: paused Spotify")
            else:
                self.status.set("Resolve audio - pause FAILED (see log)")
                log.error("Resolve audio started but Spotify pause failed")
        elif state is False:
            self.status.set("Monitoring (Spotify already paused)")
            log.info("Resolve audio started: Spotify already paused, leaving it alone")
        else:
            self.status.set("Monitoring (Spotify state unknown)")
            log.warning("Resolve audio started: Spotify state unknown, not touching it")

    def _on_audio_stop(self, now: float):
        if self.we_paused:
            if RESUME_DELAY <= 0:
                self.status.set("Resolve audio stopped - resuming Spotify")
                log.info("Resolve audio stopped: resuming immediately (no delay)")
                self._resume_now("Resolve audio stopped (no delay)")
                return
            self.resume_deadline = now + RESUME_DELAY
            self.status.set("Resolve audio stopped - resuming Spotify in %.1fs" % RESUME_DELAY)
            log.info("Resolve audio stopped: resume scheduled in %.1fs", RESUME_DELAY)
        else:
            self.status.set("Monitoring Resolve (silent)")
            log.info("Resolve audio stopped: nothing to resume")

    def _resume_now(self, reason: str):
        if not self.we_paused:
            return
        state = self.spotify.is_playing()
        if state is True:
            log.info("%s: Spotify already playing (manual override), leaving it", reason)
            self.we_paused = False
            self.resume_deadline = None
            return
        if self.spotify.resume():
            log.info("%s: resumed Spotify", reason)
        else:
            log.error("%s: Spotify resume FAILED", reason)
        self.we_paused = False
        self.resume_deadline = None

    # -- main loop -------------------------------------------------------------

    def run(self):
        log.info("audio monitor starting (poll %.2fs, threshold %.3f)",
                 POLL_INTERVAL, ACTIVE_PEAK_THRESHOLD)
        self.status.set("Waiting for Resolve...")
        try:
            self._loop()
        except Exception:
            log.exception("audio monitor crashed")
        finally:
            self._resume_now("shutdown")
            try:
                self.meter.close()
            except Exception:
                pass
            # Release the main thread / tray pump on every exit path.
            self.shutdown.set()
            self.status.set("Stopped")
            log.info("audio monitor stopped")

    def _loop(self):
        while not self.shutdown.is_set():
            if os.path.exists(STOP_FILE):
                log.info("stop file requested shutdown")
                break
            now = time.monotonic()
            if self.resume_deadline is not None and now >= self.resume_deadline:
                self._resume_now("Resolve audio stopped %.1fs" % RESUME_DELAY)
                if not self.detector.active:
                    self.status.set("Monitoring Resolve (silent)")

            try:
                found, peak = self.meter.resolve_peak()
            except AudioMeterError as exc:
                self._fail_streak += 1
                if self._fail_streak == 1 or self._fail_streak % 20 == 0:
                    log.warning("audio meter failed (%d): %s", self._fail_streak, exc)
                self.status.set("Audio meter error (see log)")
                self.shutdown.wait(POLL_INTERVAL)
                continue
            self._fail_streak = 0

            if found:
                if not self._seen_resolve:
                    self._seen_resolve = True
                    self.status.set("Monitoring Resolve (silent)")
                    log.info("Resolve.exe audio session detected")
                self._gone_run = 0
            elif self._seen_resolve:
                self._gone_run += 1
                if self._gone_run >= GONE_CONFIRM_POLLS:
                    log.info("Resolve.exe audio session gone; shutting down")
                    break

            if self.scrub_detector is not None:
                self.scrub_detector.poll_now(time.monotonic())
            self._process_peak(found, peak, time.monotonic())

            self.shutdown.wait(POLL_INTERVAL)

    def _process_peak(self, found: bool, peak: float, now: float):
        """Feed one meter sample into the detector, honoring scrub suppression.

        While a scrubbing drag is active in Resolve, samples count as
        silence: scrub audio can neither pause Spotify, and if playback
        audio had paused it, the scrub transition resumes it like a stop.
        """
        suppressed = bool(self.scrub_detector is not None
                          and self.scrub_detector.is_active(now))
        if suppressed != self._scrub_suppressed:
            self._scrub_suppressed = suppressed
            if suppressed:
                self.status.set("Scrubbing in Resolve (Spotify untouched)")
                log.info("scrubbing detected: audio ignored for pause logic")
            else:
                log.info("scrubbing ended: audio monitoring resumed")
        sample_peak = None if (suppressed or not found) else peak
        for event in self.detector.feed_peak(sample_peak):
            if event == "audio_start":
                self._on_audio_start()
            elif event == "audio_stop":
                self._on_audio_stop(now)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AutoPause Spotify daemon (free edition)")
    parser.add_argument("--no-tray", action="store_true",
                        help="run without tray icon (debugging)")
    args = parser.parse_args(argv)

    _setup_logging()
    log.info("free daemon starting pid=%d", os.getpid())

    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r", encoding="utf-8") as fh:
                existing = int(fh.read().strip())
            if existing != os.getpid() and _pid_alive(existing):
                log.error("another daemon already running (pid %d); exiting", existing)
                return 3
        except (OSError, ValueError):
            pass
    with open(PID_FILE, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    if os.path.exists(STOP_FILE):
        try:
            os.remove(STOP_FILE)
        except OSError:
            pass

    shutdown = threading.Event()
    status = StatusHolder()
    scrub_detector = ScrubGestureDetector()
    monitor = AudioMonitor(SpotifyController(), AudioMeter(), shutdown, status,
                           scrub_detector=scrub_detector)
    monitor.start()
    try:
        if args.no_tray:
            try:
                while not shutdown.is_set():
                    shutdown.wait(0.2)
            except KeyboardInterrupt:
                shutdown.set()
        else:
            try:
                TrayIcon(shutdown, status).run()
            except Exception:
                log.exception("tray failed; continuing without tray icon")
                shutdown.wait()
    finally:
        shutdown.set()
        monitor.join(timeout=15)
        try:
            with open(PID_FILE, "r", encoding="utf-8") as fh:
                recorded_pid = int(fh.read().strip())
            if recorded_pid == os.getpid():
                os.remove(PID_FILE)
        except (OSError, ValueError):
            pass
        if os.path.exists(STOP_FILE):
            try:
                os.remove(STOP_FILE)
            except OSError:
                pass

    log.info("free daemon exiting cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
