@echo off
rem Builds the Windows desktop app into "dist\Voiceover Studio\".
rem   build.bat        small app; the offline engine is installed from inside the app on demand
rem   build.bat full   everything inside one multi-GB folder
cd /d "%~dp0"
set VOICEOVER_BUNDLE=lite
if /i "%~1"=="full" set VOICEOVER_BUNDLE=full

rem PyInstaller cannot clear its old output when Windows marks the folders read-only.
if exist "dist\Voiceover Studio" rd /s /q "dist\Voiceover Studio"
if exist "build\desktop" rd /s /q "build\desktop"

rem Versions the offline engine add-on installs, taken from uv.lock. PyTorch is left out: the app
rem picks the build that matches the user's graphics card.
uv export --frozen --extra local --no-dev --no-hashes --no-annotate --no-header --no-emit-project | findstr /v /b /c:"torch==" /c:"torchaudio==" > app\local-constraints.txt

uv run --extra local --extra desktop pyinstaller desktop.spec --noconfirm
if errorlevel 1 exit /b 1
if "%VOICEOVER_BUNDLE%"=="full" exit /b 0

rem The installer, if Inno Setup 6 is installed (https://jrsoftware.org/isinfo.php).
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo Inno Setup 6 not found: built the app folder only, no installer.
  exit /b 0
)
for /f "delims=" %%v in ('uv version --short') do set "APP_VERSION=%%v"
"%ISCC%" /Qp /DAppVersion=%APP_VERSION% installer.iss
