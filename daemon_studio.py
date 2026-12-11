"""AutoPause Spotify daemon (Studio edition).

Polls DaVinci Resolve's timeline timecode through the external scripting API
(`scriptapp("Resolve")`) and pauses Spotify while the timeline is playing.
External scripting and in-app Python require DaVinci Resolve Studio since
21.1; for the free edition use daemon_free.py (WASAPI audio detection).

Detection (the scripting API has no play/pause state):
  - playhead moving continuously at a plausible playback speed across
    consecutive polls  -> playback is running
  - playhead still / a large jump (scrub, seek, timeline switch) -> stopped
There is no documented playback-state API in Resolve 21.x (verified against
DaVinciResolveScript.pyi), so this heuristic is the only available signal.
Slow scrubbing that moves at playback-like speed can be misread as playback;
that is an accepted limitation.

Lifecycle: started/stopped by the Workspace Script toggle
(workspace_script/AutoPauseSpotify.py), exits when Resolve disappears or a
stop file appears. On any shutdown, Spotify is resumed if this daemon was
the one that paused it.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

from spotify_control import SpotifyController

log = logging.getLogger("autopause")

POLL_INTERVAL = 0.15          # seconds between timecode polls (<0.5s latency goal)
RESUME_DELAY = 0.0            # trial: no added delay before resuming Spotify
CONNECT_TIMEOUT = 10.0        # give up if Resolve never becomes connectable
FAIL_STREAK_LIMIT = 20        # consecutive poll errors before assuming Resolve is gone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(BASE_DIR, "autopause.pid")
STOP_FILE = os.path.join(BASE_DIR, "autopause.stop")
LOG_FILE = os.path.join(BASE_DIR, "autopause.log")

RESOLVE_MODULES_DIR = os.path.join(
    os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
    "Blackmagic Design", "DaVinci Resolve", "Support", "Developer",
    "Scripting", "Modules",
)


# --------------------------------------------------------------------------
# Pure playback detection (unit-tested in tests/test_detector.py)
# --------------------------------------------------------------------------

def parse_timecode_to_seconds(timecode, fps: float = 25.0) -> float | None:
    """Parse 'HH:MM:SS:FF' (or with ';' drop-frame separators) to seconds."""
    if timecode is None:
        return None
    text = str(timecode).strip().replace(";", ":")
    parts = text.split(":")
    try:
        if len(parts) == 4:
            hh, mm, ss, ff = (int(p) for p in parts)
            fps_val = fps if fps and fps > 0 else 25.0
            return hh * 3600 + mm * 60 + ss + ff / fps_val
        if len(parts) == 3:
            hh, mm, ss = (int(p) for p in parts)
            return hh * 3600 + mm * 60 + ss
    except ValueError:
        return None
    return None


class PlaybackDetector:
    """Turn timecode samples into 'play_start' / 'stop' events.

    A sample is a movement *candidate* when the playhead moved a plausible
    playback amount since the previous sample: not still, not a big jump
    (scrub/seek typically jumps far or at impossible speed). Playback is
    confirmed after CONFIRM_MOVING consecutive candidates and stopped after
    CONFIRM_STILL consecutive non-candidates, so a single seek while playing
    (one odd sample, then continuous again) does not flap the state.
    """

    CONFIRM_MOVING = 2
    CONFIRM_STILL = 2
    MAX_STEP_SECONDS = 2.5
    MAX_SPEED = 12.0
    MIN_MOVE_SECONDS = 0.001

    def __init__(self):
        self.playing = False
        self._prev_sample = None
        self._prev_time = None
        self._moving_run = 0
        self._still_run = 0

    def reset(self):
        self.playing = False
        self._prev_sample = None
        self._prev_time = None
        self._moving_run = 0
        self._still_run = 0

    def feed(self, sample, now: float):
        """sample: float seconds, or None when there is no timeline."""
        if sample is None:
            was_playing = self.playing
            self.reset()
            return ["stop"] if was_playing else []

        if self._prev_sample is None:
            self._prev_sample = sample
            self._prev_time = now
            return []

        dt = now - self._prev_time
        delta = sample - self._prev_sample
        self._prev_sample = sample
        self._prev_time = now
        if dt <= 0:
            dt = POLL_INTERVAL

        speed = abs(delta) / dt
        candidate = (
            abs(delta) > self.MIN_MOVE_SECONDS
            and abs(delta) <= self.MAX_STEP_SECONDS
            and speed <= self.MAX_SPEED
        )

        if self.playing:
            if candidate:
                self._still_run = 0
                return []
            self._still_run += 1
            if self._still_run >= self.CONFIRM_STILL:
                self.playing = False
                self._still_run = 0
                self._moving_run = 0
                return ["stop"]
            return []

        if candidate:
            self._moving_run += 1
            if self._moving_run >= self.CONFIRM_MOVING:
                self.playing = True
                self._moving_run = 0
                return ["play_start"]
        else:
            self._moving_run = 0
        return []


# --------------------------------------------------------------------------
# Daemon core
# --------------------------------------------------------------------------

class StatusHolder:
    def __init__(self):
        self._lock = threading.Lock()
        self._text = "Starting..."

    def set(self, text: str):
        with self._lock:
            self._text = text

    def get(self) -> str:
        with self._lock:
            return self._text


def _timeline_fps(timeline) -> float:
    try:
        settings = timeline.GetSettings()
    except Exception:
        settings = None
    candidates = []
    if settings is not None:
        for attr in ("timelineFrameRate", "timelineEditFrameRate"):
            val = settings.get(attr) if isinstance(settings, dict) else getattr(settings, attr, None)
            candidates.append(val)
    get_setting = getattr(timeline, "GetSetting", None)
    if callable(get_setting):
        for key in ("timelineFrameRate", "timelineEditFrameRate"):
            try:
                candidates.append(get_setting(key))
            except Exception:
                pass
    for val in candidates:
        try:
            fps = float(str(val).strip())
        except (TypeError, ValueError):
            continue
        if 1.0 <= fps <= 240.0:
            return fps
    return 25.0


class ResolveMonitor(threading.Thread):
    def __init__(self, spotify: SpotifyController, shutdown: threading.Event, status: StatusHolder):
        super().__init__(name="resolve-monitor", daemon=True)
        self.spotify = spotify
        self.shutdown = shutdown
        self.status = status
        self.detector = PlaybackDetector()
        self.we_paused = False
        self.resume_deadline = None
        self.fatal_error = None
        self._resolve = None
        self._bmd = None
        self._connected_once = False
        self._connect_started = time.monotonic()
        self._fail_streak = 0
        self._timeline_name = None
        self._fps = 25.0
        self._poll_count = 0

    # -- Resolve connection -------------------------------------------------

    def _connect(self):
        if self._bmd is None:
            try:
                import DaVinciResolveScript as bmd
            except ImportError:
                if RESOLVE_MODULES_DIR not in sys.path:
                    sys.path.insert(0, RESOLVE_MODULES_DIR)
                import DaVinciResolveScript as bmd
            self._bmd = bmd
        return self._bmd.scriptapp("Resolve")

    # -- Spotify actions ------------------------------------------------------

    def _on_play_start(self):
        self.resume_deadline = None
        state = self.spotify.is_playing()
        if state is True:
            if self.spotify.pause():
                self.we_paused = True
                self.status.set("Resolve playing - Spotify paused by AutoPause")
                log.info("playback started: paused Spotify")
            else:
                self.status.set("Resolve playing - pause FAILED (see log)")
                log.error("playback started but Spotify pause failed")
        elif state is False:
            self.status.set("Monitoring Resolve (Spotify already paused)")
            log.info("playback started: Spotify already paused, leaving it alone")
        else:
            self.status.set("Monitoring Resolve (Spotify state unknown)")
            log.warning("playback started: Spotify state unknown, not touching it")

    def _on_play_stop(self, now: float):
        if self.we_paused:
            if RESUME_DELAY <= 0:
                self.status.set("Resolve stopped - resuming Spotify")
                log.info("playback stopped: resuming immediately (no delay)")
                self._resume_now("playback stopped (no delay)")
                return
            self.resume_deadline = now + RESUME_DELAY
            self.status.set("Resolve stopped - resuming Spotify in %.1fs" % RESUME_DELAY)
            log.info("playback stopped: resume scheduled in %.1fs", RESUME_DELAY)
        else:
            self.status.set("Monitoring Resolve")
            log.info("playback stopped: nothing to resume")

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

    # -- main loop ------------------------------------------------------------

    def run(self):
        log.info("monitor starting (poll %.2fs)", POLL_INTERVAL)
        self.status.set("Waiting for Resolve...")
        try:
            self._loop()
        except Exception:
            log.exception("monitor loop crashed")
            self.fatal_error = "monitor crashed (see log)"
        finally:
            self._resume_now("shutdown")
            # Every loop-exit path (stop file, Resolve gone, fatal, crash)
            # must release the main thread / tray pump waiting on this event.
            self.shutdown.set()
            self.status.set("Stopped")
            log.info("monitor stopped")

    def _loop(self):
        while not self.shutdown.is_set():
            if os.path.exists(STOP_FILE):
                log.info("stop file requested shutdown")
                break
            now = time.monotonic()
            if self.resume_deadline is not None and now >= self.resume_deadline:
                self._resume_now("playback stopped %.1fs" % RESUME_DELAY)
                if not self.detector.playing:
                    self.status.set("Monitoring Resolve")

            try:
                sample = self._poll_once()
            except Exception as exc:  # Resolve busy/closed mid-call etc.
                self._fail_streak += 1
                if self._fail_streak == 1 or self._fail_streak % 20 == 0:
                    log.warning("Resolve poll failed (%d): %s", self._fail_streak, exc)
                if self._fail_streak >= FAIL_STREAK_LIMIT:
                    if self._connected_once:
                        log.info("Resolve appears gone (%d consecutive failures)", self._fail_streak)
                        break
                    if time.monotonic() - self._connect_started > CONNECT_TIMEOUT:
                        self._fatal_connect()
                        break
                self.shutdown.wait(POLL_INTERVAL)
                continue
            self._fail_streak = 0

            if self.fatal_error:
                break

            for event in self.detector.feed(sample, time.monotonic()):
                if event == "play_start":
                    self._on_play_start()
                elif event == "stop":
                    self._on_play_stop(time.monotonic())

            self.shutdown.wait(POLL_INTERVAL)

    def _fatal_connect(self):
        self.fatal_error = (
            "Could not connect to Resolve. Enable Preferences > System > General > "
            "External scripting = Local, then toggle AutoPause again."
        )
        log.error(self.fatal_error)
        self.shutdown.set()

    def _poll_once(self):
        """Return current playhead seconds, or None if no timeline is open."""
        if self._resolve is None:
            resolve = self._connect()
            if resolve is None:
                if not self._connected_once and (
                        time.monotonic() - self._connect_started > CONNECT_TIMEOUT):
                    self._fatal_connect()
                return None
            self._resolve = resolve
            self._connected_once = True
            log.info("connected to Resolve")
            self.status.set("Monitoring Resolve")

        timeline = self._resolve.GetCurrentTimeline()
        if timeline is None:
            self._timeline_name = None
            return None

        try:
            name = timeline.GetName()
        except Exception:
            name = None
        if name != self._timeline_name:
            if self._timeline_name is not None:
                # Timeline switched: end whatever the old timeline was doing.
                for event in self.detector.feed(None, time.monotonic()):
                    if event == "stop":
                        self._on_play_stop(time.monotonic())
            self._timeline_name = name
            self._fps = _timeline_fps(timeline)
            self._poll_count = 0

        self._poll_count += 1
        if self._poll_count % 30 == 0:
            self._fps = _timeline_fps(timeline)

        return parse_timecode_to_seconds(timeline.GetCurrentTimecode(), self._fps)


# --------------------------------------------------------------------------
# Tray icon (pywin32, no extra dependencies)
# --------------------------------------------------------------------------

WM_TRAY = 0x0400 + 20  # WM_USER + 20
ID_STOP = 1001
ID_STATUS = 1002


class TrayIcon:
    def __init__(self, shutdown: threading.Event, status: StatusHolder):
        self.shutdown = shutdown
        self.status = status
        self._hwnd = None
        self._nid = None

    def run(self):
        try:
            import win32api
            import win32con
            import win32gui
        except Exception as exc:
            log.warning("tray unavailable (%s); running without tray icon", exc)
            self.shutdown.wait()
            return
        self._win32api, self._win32con, self._win32gui = win32api, win32con, win32gui
        # pywin32 builds vary in exposing NIF_*/NIM_* in win32con; use the
        # documented numeric values when they are missing.
        nif_message = getattr(win32con, "NIF_MESSAGE", 0x00000001)
        nif_icon = getattr(win32con, "NIF_ICON", 0x00000002)
        nif_tip = getattr(win32con, "NIF_TIP", 0x00000004)
        nim_add = getattr(win32con, "NIM_ADD", 0)
        nim_delete = getattr(win32con, "NIM_DELETE", 2)
        self._nim_delete = nim_delete

        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.lpfnWndProc = self._wnd_proc
        wc.lpszClassName = "AutoPauseSpotifyTray"
        wc.hInstance = hinst
        try:
            atom = win32gui.RegisterClass(wc)
        except Exception:
            atom = wc.lpszClassName
        hwnd = win32gui.CreateWindow(
            atom, "AutoPause Spotify", 0, 0, 0, 0, 0, 0, 0, hinst, None)
        self._hwnd = hwnd
        icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        flags = nif_icon | nif_message | nif_tip
        self._nid = (hwnd, 1, flags, WM_TRAY, icon,
                     "AutoPause Spotify\nMonitoring DaVinci Resolve playback")
        win32gui.Shell_NotifyIcon(nim_add, self._nid)
        log.info("tray icon created")
        try:
            while not self.shutdown.is_set():
                win32gui.PumpWaitingMessages()
                time.sleep(0.05)
        finally:
            try:
                win32gui.Shell_NotifyIcon(self._nim_delete, self._nid)
            except Exception:
                pass
            try:
                win32gui.DestroyWindow(hwnd)
            except Exception:
                pass
            log.info("tray icon removed")

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        win32con = self._win32con
        win32gui = self._win32gui
        if msg == WM_TRAY:
            if lparam == win32con.WM_RBUTTONUP:
                self._show_menu(hwnd)
            return 0
        if msg == win32con.WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == ID_STOP:
                log.info("stop requested from tray menu")
                self.shutdown.set()
            return 0
        if msg == win32con.WM_CLOSE:
            self.shutdown.set()
            win32gui.DestroyWindow(hwnd)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_menu(self, hwnd):
        win32con = self._win32con
        win32gui = self._win32gui
        menu = win32gui.CreatePopupMenu()
        try:
            win32gui.AppendMenu(
                menu, win32con.MF_STRING | win32con.MF_DISABLED, ID_STATUS,
                "Status: " + self.status.get())
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(
                menu, win32con.MF_STRING, ID_STOP,
                "Stop AutoPause (resumes Spotify if we paused it)")
            pos = win32gui.GetCursorPos()
            win32gui.SetForegroundWindow(hwnd)
            win32gui.TrackPopupMenu(
                menu, win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON,
                pos[0], pos[1], 0, hwnd, None)
        finally:
            win32gui.DestroyMenu(menu)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def _pid_alive(pid) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _setup_logging():
    if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000:
        try:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        except OSError:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AutoPause Spotify daemon")
    parser.add_argument("--no-tray", action="store_true",
                        help="run without tray icon (debugging)")
    args = parser.parse_args(argv)

    _setup_logging()
    log.info("daemon starting pid=%d", os.getpid())

    # Single-instance guard: refuse to start over a live pid file.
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
    monitor = ResolveMonitor(SpotifyController(), shutdown, status)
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
                # The tray is an accessory; never let it kill monitoring.
                log.exception("tray failed; continuing without tray icon")
                shutdown.wait()
    finally:
        shutdown.set()
        monitor.join(timeout=15)
        try:
            with open(PID_FILE, "r", encoding="utf-8") as fh:
                recorded_pid = int(fh.read().strip())
            # Remove only after the handle is closed (required on Windows).
            if recorded_pid == os.getpid():
                os.remove(PID_FILE)
        except (OSError, ValueError):
            pass
        if os.path.exists(STOP_FILE):
            try:
                os.remove(STOP_FILE)
            except OSError:
                pass

    if monitor.fatal_error:
        log.error("fatal: %s", monitor.fatal_error)
        return 2
    log.info("daemon exiting cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
