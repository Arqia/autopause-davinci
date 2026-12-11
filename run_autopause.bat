@echo off
rem AutoPause Spotify (free edition) launcher.
rem Starts the audio-based daemon detached (no console window).
rem Stop it from the tray icon (right-click > Stop AutoPause).
set "PY=C:\Python314\pythonw.exe"
if not exist "%PY%" set "PY=pythonw"
start "" "%PY%" "%~dp0daemon_free.py"
