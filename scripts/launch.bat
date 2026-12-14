@echo off
setlocal
set "NoDefaultCurrentDirectoryInExePath=1"
set "APP_DIR=%~dp0.."
for %%I in ("%APP_DIR%") do set "APP_DIR=%%~fI"

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%APP_DIR%\BlackExplorer.pyw" %*
    exit /b 0
)

where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw -3 "%APP_DIR%\BlackExplorer.pyw" %*
    exit /b 0
)

where python >nul 2>&1
if %errorlevel%==0 (
    start "" python "%APP_DIR%\BlackExplorer.pyw" %*
    exit /b 0
)

echo Python 3.9+ with Tkinter is required to run BlackExplorer.
echo Download from https://www.python.org/downloads/ or run: winget install -e --id Python.Python.3.12
pause
exit /b 1
