@echo off
setlocal
title KiForge
cd /d "%~dp0"

rem ------------------------------------------------------------------
rem  If a virtual environment exists, use its Python,
rem  otherwise fall back to the system Python from PATH.
rem  NOTE: this file is ASCII-only on purpose. cmd.exe parses .bat
rem  files in the console OEM codepage (CP866 on Russian Windows),
rem  and any non-ASCII text here breaks the parser.
rem ------------------------------------------------------------------
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

rem ------------------------------------------------------------------
rem  Run the app. The cmd window lives exactly as long as KiForge:
rem  close the program - the window closes together with it.
rem  Russian messages printed by the app itself are safe: Python 3
rem  talks to the console through the Unicode API, not the codepage.
rem ------------------------------------------------------------------
"%PY%" main.py

rem ------------------------------------------------------------------
rem  The window stays open ONLY on a crash, so the error text can be
rem  read. On a normal exit the window closes right away.
rem ------------------------------------------------------------------
if %errorlevel% neq 0 (
    echo.
    echo [KiForge] The program exited with an error - see the message above.
    pause
)

endlocal
exit /b 0


rem ==================================================================
rem  Variant B: run without a cmd window at all. Replace the whole
rem  file with the two lines below - then the console disappears right
rem  after the launch. Downside: if startup fails, the error text is
rem  not visible anywhere.
rem
rem  @echo off
rem  start "" "%~dp0.venv\Scripts\pythonw.exe" main.py
rem ==================================================================
