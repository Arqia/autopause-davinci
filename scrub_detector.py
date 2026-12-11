"""Scrubbing-gesture detector for the free-edition daemon (polling-based).

While the user drags with the left mouse button inside DaVinci Resolve
(press + horizontal movement of at least the threshold, sampled at the
monitor's poll cadence), audio produced by scrubbing must not pause
Spotify. The monitor calls poll_now() once per poll (~150 ms) and treats
samples as silence while is_active() is true.

This deliberately does NOT use a WH_MOUSE_LL hook: a Python ctypes hook
callback runs for every mouse movement on the system and measurably lags
the user's pointer. Polling GetForegroundWindow / GetAsyncKeyState /
GetCursorPos from the existing monitor thread has no such effect.
"""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

log = logging.getLogger("autopause.scrub")

VK_LBUTTON = 0x01


class ScrubGestureDetector:
    def __init__(self, drag_threshold_px: int = 24, linger_seconds: float = 0.6,
                 resolve_process: str = "Resolve.exe"):
        self.drag_threshold_px = drag_threshold_px
        self.linger_seconds = linger_seconds
        self.resolve_process = resolve_process.lower()
        self._down = False
        self._down_in_resolve = False
        self._start_x = 0
        self._scrubbing = False
        self._scrub_until = 0.0
        self._fg_cache_hwnd = None
        self._fg_cache_result = False
        self._poll_error_logged = False

    # -- pure gesture logic (also fed by sampled poll updates) ----------------

    def process_event(self, kind: str, x: int, y: int,
                      foreground_is_resolve: bool, now: float):
        if kind == "down":
            self._down = True
            self._down_in_resolve = bool(foreground_is_resolve)
            self._start_x = x
            self._scrubbing = False
        elif kind == "move":
            if self._down and self._down_in_resolve:
                if abs(x - self._start_x) >= self.drag_threshold_px:
                    self._scrubbing = True
        elif kind == "up":
            if self._scrubbing:
                self._scrub_until = now + self.linger_seconds
            self._down = False
            self._down_in_resolve = False
            self._scrubbing = False
        elif kind == "wheel":
            if foreground_is_resolve:
                self._scrub_until = max(self._scrub_until, now + self.linger_seconds)

    def update_sample(self, foreground_is_resolve: bool, lbutton_down: bool,
                      cursor_x: int, now: float):
        """Feed one sampled poll (button state + cursor x) into the tracker."""
        if lbutton_down and not self._down:
            self.process_event("down", cursor_x, 0, foreground_is_resolve, now)
        elif lbutton_down and self._down:
            self.process_event("move", cursor_x, 0, False, now)
        elif not lbutton_down and self._down:
            self.process_event("up", cursor_x, 0, False, now)

    def is_active(self, now: float | None = None) -> bool:
        if now is None:
            now = time.monotonic()
        return self._scrubbing or now < self._scrub_until

    # -- OS sampling ------------------------------------------------------------

    def _foreground_is_resolve(self) -> bool:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        if hwnd == self._fg_cache_hwnd:
            return self._fg_cache_result
        from audio_meter import _process_image_name
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        result = _process_image_name(pid.value).lower() == self.resolve_process
        self._fg_cache_hwnd = hwnd
        self._fg_cache_result = result
        return result

    def poll_now(self, now: float | None = None) -> bool:
        """Sample foreground window / button / cursor once; return is_active."""
        if now is None:
            now = time.monotonic()
        try:
            point = _POINT()
            _user32.GetCursorPos(ctypes.byref(point))
            down = bool(_user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
            self.update_sample(self._foreground_is_resolve(), down, point.x, now)
        except Exception:
            if not self._poll_error_logged:
                self._poll_error_logged = True
                log.warning("scrub polling failed; suppression may not work",
                            exc_info=True)
        return self.is_active(now)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = ctypes.c_void_p
_user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                             ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
