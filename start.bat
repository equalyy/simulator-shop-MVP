@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; assert (3, 11) <= sys.version_info[:2] < (3, 15)" >nul 2>&1
    if not errorlevel 1 goto dependencies
)

for %%V in (3.12 3.13 3.14 3.11) do (
    py -%%V -c "import venv" >nul 2>&1
    if not errorlevel 1 (
        set "SHOP_PYTHON=py -%%V"
        goto create_venv
    )
)
python -c "import sys, venv; assert (3, 11) <= sys.version_info[:2] < (3, 15)" >nul 2>&1
if not errorlevel 1 (
    set "SHOP_PYTHON=python"
    goto create_venv
)

echo Installing Python 3.12 for the current user...
where winget >nul 2>&1
if not errorlevel 1 (
    winget install --id Python.Python.3.12 --exact --source winget --scope user --accept-package-agreements --accept-source-agreements --disable-interactivity
    if not errorlevel 1 goto installed
)

call :download_python
if errorlevel 1 goto failure

:installed
set "SHOP_PYTHON=py -3.12"
py -3.12 -c "import venv" >nul 2>&1
if not errorlevel 1 goto create_venv
for %%D in (Python312 Python312-32 Python312-arm64) do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
        "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" -m venv ".venv"
        if errorlevel 1 goto failure
        goto dependencies
    )
)
echo Python was installed. Close this window and run start.bat again to refresh PATH.
goto failure

:create_venv
%SHOP_PYTHON% -m venv ".venv"
if errorlevel 1 goto failure

:dependencies
".venv\Scripts\python.exe" -m pip --version >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m ensurepip --upgrade
    if errorlevel 1 goto failure
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r "%~dp0requirements.txt"
if errorlevel 1 goto failure
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 goto failure
".venv\Scripts\python.exe" "%~dp0app.py" --auto-port --open
if errorlevel 1 goto failure
exit /b 0

:failure
echo.
echo Setup or startup failed. See the error above.
pause
exit /b 1

:download_python
rem Installer SHA-256 values from the Python.Python.3.12 3.12.10 winget manifest.
set "SHOP_ARCH=%PROCESSOR_ARCHITEW6432%"
if not defined SHOP_ARCH set "SHOP_ARCH=%PROCESSOR_ARCHITECTURE%"
if /i "%SHOP_ARCH%"=="AMD64" (
    set "SHOP_INSTALL_FILE=python-3.12.10-amd64.exe"
    set "SHOP_INSTALL_HASH=67B5635E80EA51072B87941312D00EC8927C4DB9BA18938F7AD2D27B328B95FB"
)
if /i "%SHOP_ARCH%"=="ARM64" (
    set "SHOP_INSTALL_FILE=python-3.12.10-arm64.exe"
    set "SHOP_INSTALL_HASH=377AC8FD478987940088E879441E702A71B53164D2A1E6F1D51FF77A7E470258"
)
if /i "%SHOP_ARCH%"=="x86" (
    set "SHOP_INSTALL_FILE=python-3.12.10.exe"
    set "SHOP_INSTALL_HASH=FDFE385B94F5B8785A0226A886979527FD26EB65DEFDBF29992FD22CC4B0E31E"
)
if not defined SHOP_INSTALL_HASH (
    echo Unsupported processor architecture: %SHOP_ARCH%
    exit /b 1
)
set "SHOP_INSTALLER=%TEMP%\shop-python-%RANDOM%-%RANDOM%.exe"
echo Downloading the verified Python installer from python.org...
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; Invoke-WebRequest -UseBasicParsing -Uri ('https://www.python.org/ftp/python/3.12.10/' + $env:SHOP_INSTALL_FILE) -OutFile $env:SHOP_INSTALLER; if ((Get-FileHash -LiteralPath $env:SHOP_INSTALLER -Algorithm SHA256).Hash -ne $env:SHOP_INSTALL_HASH) { throw 'Python installer checksum does not match.' }"
if errorlevel 1 (
    if exist "%SHOP_INSTALLER%" del /q "%SHOP_INSTALLER%"
    exit /b 1
)
start "" /wait "%SHOP_INSTALLER%" /quiet InstallAllUsers=0 Include_launcher=0 Include_test=0 PrependPath=0 TargetDir="%LOCALAPPDATA%\Programs\Python\Python312"
set "SHOP_INSTALL_CODE=%ERRORLEVEL%"
del /q "%SHOP_INSTALLER%"
exit /b %SHOP_INSTALL_CODE%
