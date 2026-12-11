# AutoPauseSpotify - toggle launcher (Workspace Script)
#
# Install by running install.py in the project folder; it copies this file to
#   %APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\
# Then in Resolve: Workspace > Scripts > Utility > AutoPauseSpotify
#
# Click once  -> starts the external daemon (daemon.py) detached.
# Click again -> requests a graceful stop (stop file); the daemon resumes
#                Spotify first if it was the one that paused it, then exits.
# The daemon also exits on its own when Resolve closes.

import ctypes
import os
import subprocess
import sys

PROJECT_DIR = os.environ.get(
    "AUTOPAUSE_DAVINCI_DIR",
    os.path.join(os.path.expanduser("~"), ".dev", "autopause-davinci"))
DAEMON_PATH = os.path.join(PROJECT_DIR, "daemon.py")
PID_FILE = os.path.join(PROJECT_DIR, "autopause.pid")
STOP_FILE = os.path.join(PROJECT_DIR, "autopause.stop")

PROGRAMDATA = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
RESOLVE_SCRIPT_API = os.path.join(
    PROGRAMDATA, "Blackmagic Design", "DaVinci Resolve", "Support",
    "Developer", "Scripting")
RESOLVE_SCRIPT_LIB = r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll"
PYTHON_CANDIDATES = [r"C:\Python314\python.exe", sys.executable]


def _pid_alive(pid):
    """True if a process with this pid exists (Windows, stdlib only)."""
    if not pid or pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong(0)
        kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        still_active = 259  # STILL_ACTIVE
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _read_pid():
    try:
        with open(PID_FILE, "r", encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _stop_daemon(pid):
    # Graceful: the daemon polls for this file and resumes Spotify before exiting.
    with open(STOP_FILE, "w", encoding="utf-8") as fh:
        fh.write("stop\n")
    print("AutoPauseSpotify: stop requested for daemon pid %d "
          "(it resumes Spotify if needed, then exits)" % pid)


def _start_daemon():
    if not os.path.isfile(DAEMON_PATH):
        print("AutoPauseSpotify: daemon.py not found at %s" % DAEMON_PATH)
        return
    if os.path.exists(STOP_FILE):
        try:
            os.remove(STOP_FILE)
        except OSError:
            pass

    python_exe = None
    for candidate in PYTHON_CANDIDATES:
        if candidate and os.path.isfile(candidate):
            python_exe = candidate
            break
    if not python_exe:
        print("AutoPauseSpotify: no Python interpreter found")
        return

    env = dict(os.environ)
    env["RESOLVE_SCRIPT_API"] = RESOLVE_SCRIPT_API
    env["RESOLVE_SCRIPT_LIB"] = RESOLVE_SCRIPT_LIB
    modules_dir = os.path.join(RESOLVE_SCRIPT_API, "Modules")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = modules_dir + (os.pathsep + existing if existing else "")
    env["AUTOPAUSE_DAVINCI_DIR"] = PROJECT_DIR

    creationflags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    proc = subprocess.Popen(
        [python_exe, DAEMON_PATH],
        cwd=PROJECT_DIR,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )
    print("AutoPauseSpotify: daemon started (pid %d); tray icon should appear. "
          "Log: %s" % (proc.pid, os.path.join(PROJECT_DIR, "autopause.log")))


def main():
    pid = _read_pid()
    if pid is not None and _pid_alive(pid):
        _stop_daemon(pid)
    else:
        _start_daemon()


main()
