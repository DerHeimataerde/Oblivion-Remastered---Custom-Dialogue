@echo off
rem Custom Dialogue: opens the tool's page in your browser. Keep this window open while you use it.
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -I tools\npc_voice_ui.py %*
  goto end
)
where python >nul 2>nul
if not errorlevel 1 (
  python -I tools\npc_voice_ui.py %*
  goto end
)
echo Custom Dialogue needs Python 3.10 or later: https://www.python.org/downloads/
echo In its installer, tick "Add python.exe to PATH", then start this again.
:end
pause
