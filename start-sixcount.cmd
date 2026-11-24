@echo off
py -3.12 -B -X utf8 "%~dp0tools\start_sixcount.py" %*
if errorlevel 1 pause
