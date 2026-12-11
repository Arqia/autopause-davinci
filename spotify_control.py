"""Spotify control: spotify_cli.exe primary, PowerShell SMTC fallback.

Both paths use absolute pause/resume (never a blind media-key toggle) and can
report whether Spotify is currently playing, which the daemon needs for its
conditional-resume logic.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess

log = logging.getLogger("autopause.spotify")

CLI_TIMEOUT = 5
SMTC_TIMEOUT = 20


def default_cli_path() -> str:
    appdata = os.environ.get("APPDATA", "")
    return os.path.join(appdata, "Spotify", "spotify_cli.exe")


def parse_now_playing_json(text: str):
    """Return True/False for is_playing, or None if not parseable.

    Verified output shape (2026-12-11):
    {"currently_playing": {"description": "...", "uri": "...", "is_playing": true}}
    """
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    current = data.get("currently_playing")
    if isinstance(current, dict) and isinstance(current.get("is_playing"), bool):
        return current["is_playing"]
    if isinstance(data.get("is_playing"), bool):
        return data["is_playing"]
    return None


# PowerShell 5.1 SMTC helper. Mode comes from $env:AUTOPAUSE_SMTC_MODE
# ("state" | "pause" | "play") to avoid quoting problems. Prints exactly one
# result token on the last line: PLAYING / PAUSED / NOT_FOUND / OK / FAIL.
SMTC_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1)
function AwaitOp($op, $type) {
    $task = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
    return $task.Result
}
function AwaitAction($op) {
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1)
    $task = $asTask.Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
}
$mgrType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
$mgr = AwaitOp($mgrType::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$session = $null
foreach ($s in $mgr.GetSessions()) {
    if ($s.SourceAppUserModelId -eq 'Spotify.exe') { $session = $s; break }
}
if ($null -eq $session) { Write-Output 'NOT_FOUND'; exit 0 }
$mode = $env:AUTOPAUSE_SMTC_MODE
if ($mode -eq 'state') {
    Write-Output $session.GetPlaybackInfo().PlaybackStatus.ToString()
} elseif ($mode -eq 'pause') {
    AwaitAction($session.TryPauseAsync()); Write-Output 'OK'
} elseif ($mode -eq 'play') {
    AwaitAction($session.TryPlayAsync()); Write-Output 'OK'
} else {
    Write-Output 'FAIL'
}
"""


class SpotifyController:
    def __init__(self, cli_path: str | None = None):
        self.cli_path = cli_path or default_cli_path()

    # -- subprocess helpers -------------------------------------------------

    def _run_cli(self, *args: str) -> tuple[bool, str]:
        if not os.path.isfile(self.cli_path):
            return False, f"spotify_cli.exe not found at {self.cli_path}"
        try:
            proc = subprocess.run(
                [self.cli_path, *args],
                capture_output=True, text=True, timeout=CLI_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"spotify_cli {' '.join(args)} failed to run: {exc}"
        out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            err = (proc.stderr or "").strip() or out
            return False, f"spotify_cli {' '.join(args)} exit {proc.returncode}: {err}"
        return True, out

    def _run_smtc(self, mode: str) -> tuple[bool, str]:
        powershell = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32", "WindowsPowerShell", "v1.1", "powershell.exe",
        )
        if not os.path.isfile(powershell):
            powershell = "powershell.exe"
        env = dict(os.environ)
        env["AUTOPAUSE_SMTC_MODE"] = mode
        try:
            proc = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", SMTC_SCRIPT],
                capture_output=True, text=True, timeout=SMTC_TIMEOUT, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"SMTC {mode} failed to run: {exc}"
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        # PlaybackStatus.ToString() yields PascalCase ("Playing"); normalize.
        token = lines[-1].strip().upper() if lines else ""
        if proc.returncode != 0 or token not in (
                "PLAYING", "PAUSED", "STOPPED", "ENDED", "CHANGING",
                "NOT_FOUND", "OK", "FAIL"):
            err = (proc.stderr or "").strip()
            return False, f"SMTC {mode} unexpected output (rc={proc.returncode}): {token} {err}"
        return True, token

    # -- state --------------------------------------------------------------

    def is_playing(self):
        """True = playing, False = paused/stopped, None = unknown."""
        ok, out = self._run_cli("now-playing", "--format", "json")
        if ok:
            state = parse_now_playing_json(out)
            if state is not None:
                return state
            log.warning("spotify_cli now-playing unparseable: %r", out[:200])
        else:
            log.warning("spotify_cli state failed, trying SMTC: %s", out)
        ok, token = self._run_smtc("state")
        if not ok:
            log.warning("SMTC state failed: %s", token)
            return None
        if token == "NOT_FOUND":
            return False
        if token == "PLAYING":
            return True
        if token in ("PAUSED", "STOPPED", "ENDED"):
            return False
        return None

    # -- absolute control ---------------------------------------------------

    def pause(self) -> bool:
        ok, out = self._run_cli("pause")
        if ok:
            log.info("spotify_cli pause OK")
            return True
        log.warning("spotify_cli pause failed (%s); trying SMTC", out)
        ok, token = self._run_smtc("pause")
        if ok and token == "OK":
            log.info("SMTC pause OK")
            return True
        log.error("pause failed via both paths (SMTC: %s)", token)
        return False

    def resume(self) -> bool:
        ok, out = self._run_cli("resume")
        if ok:
            log.info("spotify_cli resume OK")
            return True
        log.warning("spotify_cli resume failed (%s); trying SMTC", out)
        ok, token = self._run_smtc("play")
        if ok and token == "OK":
            log.info("SMTC play OK")
            return True
        log.error("resume failed via both paths (SMTC: %s)", token)
        return False
