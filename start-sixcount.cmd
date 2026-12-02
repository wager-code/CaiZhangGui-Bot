@echo off
setlocal
set "sixCountVersionCheck=import sys; sys.exit(sys.version_info[:2] != (3, 12))"
set "sixCountPython=%~dp0local\venv\Scripts\python.exe"
set "sixCountPythonArgs="
if exist "%sixCountPython%" (
    "%sixCountPython%" -c "%sixCountVersionCheck%" >nul 2>&1
    if not errorlevel 1 goto run
)

py -3.12 -c "%sixCountVersionCheck%" >nul 2>&1
if not errorlevel 1 (
    set "sixCountPython=py"
    set "sixCountPythonArgs=-3.12"
    goto run
)

python -c "%sixCountVersionCheck%" >nul 2>&1
if not errorlevel 1 (
    set "sixCountPython=python"
    goto run
)

>&2 echo SixCount requires Python 3.12. Install it or create local\venv with Python 3.12.
pause
exit /b 2

:run
"%sixCountPython%" %sixCountPythonArgs% -B -X utf8 "%~dp0tools\start_sixcount.py" %*
set "sixCountExitCode=%errorlevel%"
if not "%sixCountExitCode%"=="0" pause
exit /b %sixCountExitCode%
