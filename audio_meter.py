"""Per-process WASAPI audio session peak meter (stdlib ctypes COM only).

Enumerates the default render endpoint's audio sessions, maps each session
to its owning process, and reads IAudioMeterInformation peak values. This
needs no Resolve API, so it works in the free DaVinci Resolve edition
(external scripting / Python inside Resolve are Studio-only since 21.1).

Single-threaded use: call snapshot() only from the thread that first calls
it (COM apartment is per-thread; the daemon's monitor thread owns this).
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

log = logging.getLogger("autopause.audio")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_str(cls, raw: str) -> "GUID":
        parts = raw.strip("{}").split("-")
        tail = bytes.fromhex(parts[3] + parts[4])
        return cls(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16),
                   (ctypes.c_ubyte * 8)(*tail))


_CLSID_MM_DEVICE_ENUMERATOR = GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMM_DEVICE_ENUMERATOR = GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAUDIO_SESSION_MANAGER2 = GUID.from_str("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_IAUDIO_SESSION_CONTROL2 = GUID.from_str("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
_IID_IAUDIO_METER_INFORMATION = GUID.from_str("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")

_ole32 = ctypes.windll.ole32
_kernel32 = ctypes.windll.kernel32
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
_ole32.CoCreateInstance.restype = ctypes.c_long
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None

CLSCTX_ALL = 23  # INPROC_SERVER | INPROC_HANDLER | LOCAL_SERVER | REMOTE_SERVER
COINIT_MULTITHREADED = 0x2
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106 as signed c_long


class AudioMeterError(RuntimeError):
    pass


def _vcall(ptr, index, restype, *typed_args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    argtypes = [ctypes.c_void_p] + [t for t, _ in typed_args]
    values = [ptr] + [v for _, v in typed_args]
    return ctypes.WINFUNCTYPE(restype, *argtypes)(fn_addr)(*values)


def _release(ptr):
    if ptr:
        _vcall(ptr, 2, wintypes.ULONG)


def _qi(ptr, iid):
    out = ctypes.c_void_p()
    hr = _vcall(ptr, 0, ctypes.c_long,
                (ctypes.POINTER(GUID), ctypes.byref(iid)),
                (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(out)))
    return out.value if hr == 0 and out.value else None


def _process_image_name(pid: int) -> str:
    if not pid:
        return ""
    handle = _kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1]
    finally:
        _kernel32.CloseHandle(handle)
    return ""


class SessionInfo:
    __slots__ = ("pid", "process_name", "state", "peak")

    def __init__(self, pid, process_name, state, peak):
        self.pid = pid
        self.process_name = process_name
        self.state = state  # 0 inactive, 1 active, 2 expired
        self.peak = peak

    def __repr__(self):
        return ("SessionInfo(pid=%r, name=%r, state=%r, peak=%r)"
                % (self.pid, self.process_name, self.state, self.peak))


class AudioMeter:
    """Snapshot WASAPI sessions on the default render endpoint."""

    def __init__(self):
        self._com_ready = False

    def _ensure_com(self):
        if self._com_ready:
            return
        hr = _ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        if hr not in (0, 1, RPC_E_CHANGED_MODE):  # S_OK, S_FALSE, already other mode
            raise AudioMeterError("CoInitializeEx failed: 0x%08X" % (hr & 0xFFFFFFFF))
        self._com_ready = True

    def close(self):
        if self._com_ready:
            _ole32.CoUninitialize()
            self._com_ready = False

    def snapshot(self) -> list[SessionInfo]:
        self._ensure_com()
        enum_ptr = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MM_DEVICE_ENUMERATOR), None, CLSCTX_ALL,
            ctypes.byref(_IID_IMM_DEVICE_ENUMERATOR), ctypes.byref(enum_ptr))
        if hr != 0 or not enum_ptr.value:
            raise AudioMeterError(
                "CoCreateInstance(MMDeviceEnumerator) failed: 0x%08X" % (hr & 0xFFFFFFFF))

        sessions: list[SessionInfo] = []
        dev_ptr = ctypes.c_void_p()
        try:
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eMultimedia=1)
            hr = _vcall(enum_ptr.value, 4, ctypes.c_long,
                        (ctypes.c_int, 0), (ctypes.c_int, 1),
                        (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(dev_ptr)))
            if hr != 0 or not dev_ptr.value:
                raise AudioMeterError(
                    "GetDefaultAudioEndpoint failed: 0x%08X" % (hr & 0xFFFFFFFF))
            try:
                sessions = self._sessions_of(dev_ptr.value)
            finally:
                _release(dev_ptr.value)
        finally:
            _release(enum_ptr.value)
        return sessions

    def _sessions_of(self, device_ptr) -> list[SessionInfo]:
        mgr = ctypes.c_void_p()
        # IMMDevice::Activate(IAudioSessionManager2)
        hr = _vcall(device_ptr, 3, ctypes.c_long,
                    (ctypes.POINTER(GUID), ctypes.byref(_IID_IAUDIO_SESSION_MANAGER2)),
                    (wintypes.DWORD, CLSCTX_ALL), (ctypes.c_void_p, None),
                    (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(mgr)))
        if hr != 0 or not mgr.value:
            raise AudioMeterError(
                "Activate(IAudioSessionManager2) failed: 0x%08X" % (hr & 0xFFFFFFFF))
        out: list[SessionInfo] = []
        try:
            se = ctypes.c_void_p()
            # IAudioSessionManager2::GetSessionEnumerator
            hr = _vcall(mgr.value, 5, ctypes.c_long,
                        (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(se)))
            if hr != 0 or not se.value:
                raise AudioMeterError(
                    "GetSessionEnumerator failed: 0x%08X" % (hr & 0xFFFFFFFF))
            try:
                count = ctypes.c_int(0)
                _vcall(se.value, 3, ctypes.c_long,
                       (ctypes.POINTER(ctypes.c_int), ctypes.byref(count)))
                for idx in range(count.value):
                    info = self._inspect(se.value, idx)
                    if info is not None:
                        out.append(info)
            finally:
                _release(se.value)
        finally:
            _release(mgr.value)
        return out

    @staticmethod
    def _inspect(session_enumerator, idx) -> SessionInfo | None:
        sc = ctypes.c_void_p()
        # IAudioSessionEnumerator::GetSession
        if _vcall(session_enumerator, 4, ctypes.c_long,
                 (ctypes.c_int, idx),
                 (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(sc))) != 0 or not sc.value:
            return None
        try:
            state = ctypes.c_int(-1)
            # IAudioSessionControl::GetState
            _vcall(sc.value, 3, ctypes.c_long,
                   (ctypes.POINTER(ctypes.c_int), ctypes.byref(state)))
            if state.value == 2:  # expired
                return None
            pid = 0
            sc2 = _qi(sc.value, _IID_IAUDIO_SESSION_CONTROL2)
            if sc2:
                try:
                    out_pid = wintypes.DWORD(0)
                    # IAudioSessionControl2::GetProcessId
                    if _vcall(sc2, 14, ctypes.c_long,
                              (ctypes.POINTER(wintypes.DWORD), ctypes.byref(out_pid))) == 0:
                        pid = out_pid.value
                finally:
                    _release(sc2)
            peak = 0.0
            meter = _qi(sc.value, _IID_IAUDIO_METER_INFORMATION)
            if meter:
                try:
                    pf = ctypes.c_float(0.0)
                    # IAudioMeterInformation::GetPeakValue
                    if _vcall(meter, 3, ctypes.c_long,
                              (ctypes.POINTER(ctypes.c_float), ctypes.byref(pf))) == 0:
                        peak = pf.value
                finally:
                    _release(meter)
            return SessionInfo(pid, _process_image_name(pid), state.value, peak)
        finally:
            _release(sc.value)

    def resolve_peak(self, process_name: str = "Resolve.exe"):
        """Return (found, peak): max peak across that process's sessions."""
        wanted = process_name.lower()
        found = False
        peak = 0.0
        for info in self.snapshot():
            if info.process_name.lower() == wanted:
                found = True
                if info.peak > peak:
                    peak = info.peak
        return found, peak
