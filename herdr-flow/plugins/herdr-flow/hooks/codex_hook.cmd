@echo off
rem Codex Windows hook launcher. Usage: codex_hook.cmd SCRIPT.py HOST
rem Codex runs commandWindows with PowerShell, or with cmd when there is no PowerShell.
rem codex.json starts this file with "cmd /d /v:on /c" and !PLUGIN_ROOT!: delayed expansion
rem expands the path after parsing, so spaces ( ) & ^ %% in the path are not read as syntax.
rem Delayed expansion is inherited from that cmd, so turn it off before using %%~dp0.
setlocal DisableDelayedExpansion
rem cmd searches the current folder before PATH, and the hook runs in the workspace.
rem Without this a py.cmd in the workspace would run as the hook, outside approval and sandbox.
set "NoDefaultCurrentDirectoryInExePath=1"
if defined HFLOW_PYTHON goto configured
py -3 "%~dp0%~1" %2
exit /b %ERRORLEVEL%
:configured
"%HFLOW_PYTHON%" "%~dp0%~1" %2
exit /b %ERRORLEVEL%
