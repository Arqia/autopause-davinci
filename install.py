"""Install / check AutoPause Spotify for the installed Resolve edition.

- Studio (21.1+): copies the Workspace Script toggle into Resolve and checks
  the external-scripting connection used by daemon_studio.py.
- Free: does NOT install the Python Workspace Script (Python scripting is
  Studio-only since 21.1, so it would never be listed). Instead it checks
  the WASAPI audio meter used by daemon_free.py, launched via
  run_autopause.bat. Any stale AutoPauseSpotify.py an earlier install put in
  the Scripts folder is removed (only if its content is ours).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(BASE_DIR, "workspace_script", "AutoPauseSpotify.py")

APPDATA = os.environ.get("APPDATA", "")
PROGRAMDATA = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
DEST_DIR = os.path.join(
    APPDATA, "Blackmagic Design", "DaVinci Resolve", "Support",
    "Fusion", "Scripts", "Utility")
DEST = os.path.join(DEST_DIR, "AutoPauseSpotify.py")
SPOTIFY_CLI = os.path.join(APPDATA, "Spotify", "spotify_cli.exe")
RESOLVE_EXE = r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe"
RESOLVE_MODULES = os.path.join(
    PROGRAMDATA, "Blackmagic Design", "DaVinci Resolve", "Support",
    "Developer", "Scripting", "Modules")


def check(label: str, ok: bool, detail: str = ""):
    print("[%s] %s%s" % ("OK  " if ok else "FAIL", label,
                         (" - " + detail) if detail else ""))
    return ok


def detect_edition() -> str:
    """Return 'studio', 'free', or 'unknown' from the uninstall registry."""
    try:
        import winreg
        base = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")
        idx = 0
        while True:
            try:
                subkey = winreg.EnumKey(base, idx)
            except OSError:
                break
            idx += 1
            # Uninstall entries are GUID-named subkeys; the edition is in
            # the DisplayName value, not the subkey name. Read every entry.
            try:
                key = winreg.OpenKey(base, subkey)
                name, _ = winreg.QueryValueEx(key, "DisplayName")
            except OSError:
                continue
            if "DaVinci Resolve" in str(name):
                return "studio" if "Studio" in str(name) else "free"
    except Exception:
        pass
    return "unknown"


def resolve_connectable() -> bool | None:
    if RESOLVE_MODULES not in sys.path:
        sys.path.insert(0, RESOLVE_MODULES)
    try:
        import DaVinciResolveScript as bmd
    except Exception as exc:
        print("  (import check failed: %s)" % exc)
        return None
    try:
        return bmd.scriptapp("Resolve") is not None
    except Exception as exc:
        print("  (scriptapp check failed: %s)" % exc)
        return None


def audio_meter_check():
    """Enumerate WASAPI sessions read-only. Returns (ok, detail)."""
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    try:
        from audio_meter import AudioMeter
        meter = AudioMeter()
        try:
            sessions = meter.snapshot()
        finally:
            meter.close()
        names = sorted({s.process_name for s in sessions if s.process_name})
        return True, "%d audio sessions (%s)" % (len(sessions), ", ".join(names[:6]))
    except Exception as exc:
        return False, str(exc)


def _is_our_stale_script() -> bool:
    try:
        with open(SOURCE, "rb") as fh:
            src = fh.read()
        with open(DEST, "rb") as fh:
            return fh.read() == src
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="only run checks, do not copy/remove files")
    args = parser.parse_args()

    print("AutoPause Spotify installation")
    print("=" * 60)
    edition = detect_edition()
    print("Detected edition: %s" % edition.upper())
    print()
    all_ok = True
    all_ok &= check("Spotify CLI", os.path.isfile(SPOTIFY_CLI), SPOTIFY_CLI)
    all_ok &= check("DaVinci Resolve", os.path.isfile(RESOLVE_EXE), RESOLVE_EXE)
    all_ok &= check("daemon_free.py", os.path.isfile(os.path.join(BASE_DIR, "daemon_free.py")), BASE_DIR)
    all_ok &= check("daemon_studio.py", os.path.isfile(os.path.join(BASE_DIR, "daemon_studio.py")), BASE_DIR)

    if edition == "studio":
        connectable = resolve_connectable()
        if connectable is True:
            check("External scripting connection", True, "scriptapp('Resolve') succeeded")
        elif connectable is False:
            check("External scripting connection", False, "scriptapp('Resolve') returned None")
            print()
            print("  -> Enable it once in Resolve: Preferences > System > General >")
            print("     External scripting = Local, then restart Resolve.")
        else:
            print("[????] External scripting connection - could not determine")
        if not args.dry_run:
            os.makedirs(DEST_DIR, exist_ok=True)
            if os.path.isfile(DEST) and not _is_our_stale_script():
                shutil.copyfile(DEST, DEST + ".bak")
                print("Existing script differed; backed up to %s" % (DEST + ".bak"))
            shutil.copyfile(SOURCE, DEST)
            print("\nInstalled Workspace Script: %s" % DEST)
        print("\nNext steps:")
        print("1. Resolve: Preferences > System > General > External scripting = Local")
        print("2. Resolve: Workspace > Scripts > Utility > AutoPauseSpotify (toggle)")
    elif edition == "free":
        ok, detail = audio_meter_check()
        all_ok &= check("WASAPI audio meter", ok, detail)
        if os.path.isfile(DEST):
            if _is_our_stale_script():
                if not args.dry_run:
                    os.remove(DEST)
                print("Removed stale AutoPauseSpotify.py from Scripts\\Utility "
                      "(Free edition never lists Python scripts).")
            else:
                print("Note: %s exists but is not ours; left untouched." % DEST)
        print("\nNext steps (free edition):")
        print("1. Double-click run_autopause.bat in this folder.")
        print("2. Tray icon = status/control (right-click > Stop AutoPause).")
        print("3. Play a timeline with sound in Resolve and watch Spotify pause.")
    else:
        print("[????] Edition unknown; run with --dry-run on the target machine.")
        print("Free -> run_autopause.bat (audio detection).")
        print("Studio -> Workspace Script toggle (timecode detection).")

    if args.dry_run:
        print("\nDry run: no files copied or removed.")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
