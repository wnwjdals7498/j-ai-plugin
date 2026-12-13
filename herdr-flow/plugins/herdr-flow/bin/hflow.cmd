@echo off
setlocal
rem cmd searches the current folder before PATH, and hflow runs in workspaces others can write to.
rem HFLOW_CWD_GUARD tells hflow.py to drop the variable again, so that commands it starts behave as before.
if not defined NoDefaultCurrentDirectoryInExePath set "HFLOW_CWD_GUARD=1"
set "NoDefaultCurrentDirectoryInExePath=1"
set "HFLOW_ENTRY=%~dp0..\scripts\hflow.py"

if defined HFLOW_PYTHON goto use_configured_python
where $PATH:py >nul 2>nul
if not errorlevel 1 goto use_python_launcher
where $PATH:python >nul 2>nul
if not errorlevel 1 goto use_python_command
echo hflow needs Python 3.9 or later. Install it or set HFLOW_PYTHON. 1>&2
exit /b 3

:use_configured_python
"%HFLOW_PYTHON%" -B "%HFLOW_ENTRY%" %*
exit /b %ERRORLEVEL%

:use_python_launcher
py -3 -B "%HFLOW_ENTRY%" %*
exit /b %ERRORLEVEL%

:use_python_command
python -B "%HFLOW_ENTRY%" %*
exit /b %ERRORLEVEL%
