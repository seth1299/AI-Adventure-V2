@echo off
setlocal

cd /d "%~dp0"

set "APP_NAME=AI Adventure Lightweight"
set "ENTRYPOINT=main.py"
if not defined PYTHON set "PYTHON=python"
set "APP_ICON=ai_adventure\data\app_icon.ico"
set "BUILD_METADATA=build\build-metadata\lightweight\build_metadata.json"
set "LIGHTWEIGHT_RUNTIME_HOOK=ai_adventure\app\pyinstaller_lightweight_runtime.py"

echo Building %APP_NAME% from "%CD%"
echo TTS narration is disabled for this build.
echo.

if not exist "%ENTRYPOINT%" (
    echo ERROR: Could not find "%ENTRYPOINT%".
    exit /b 1
)

if not exist "%APP_ICON%" (
    echo ERROR: Missing application icon: "%APP_ICON%"
    exit /b 1
)

if not exist "%LIGHTWEIGHT_RUNTIME_HOOK%" (
    echo ERROR: Missing lightweight runtime hook: "%LIGHTWEIGHT_RUNTIME_HOOK%"
    exit /b 1
)

for /f "delims=" %%I in ('"%PYTHON%" -m site --user-site 2^>nul') do set "PYTHON_USER_SITE=%%I"
if defined PYTHON_USER_SITE if exist "%PYTHON_USER_SITE%" (
    if defined PYTHONPATH (
        set "PYTHONPATH=%PYTHON_USER_SITE%;%PYTHONPATH%"
    ) else (
        set "PYTHONPATH=%PYTHON_USER_SITE%"
    )
)

rem pygame and pygame-ce share an import namespace; remove the old provider first.
"%PYTHON%" -m pip show pygame >nul 2>&1
if not errorlevel 1 (
    "%PYTHON%" -m pip uninstall -y pygame
    if errorlevel 1 exit /b 1
    "%PYTHON%" -m pip install --user --force-reinstall --no-deps "pygame-ce==2.5.8"
    if errorlevel 1 exit /b 1
)

"%PYTHON%" -m pip install --user --disable-pip-version-check --no-input --quiet -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install requirements.txt.
    exit /b 1
)

"%PYTHON%" -m ai_adventure.app.build_support --stamp-build lightweight
if errorlevel 1 exit /b 1

"%PYTHON%" -m PyInstaller --log-level ERROR --noconfirm --noconsole --onefile --clean --windowed --name "%APP_NAME%" --add-data "%BUILD_METADATA%;ai_adventure" --add-data "ai_adventure\data\context;ai_adventure\data\context" --add-data "%APP_ICON%;ai_adventure\data" --add-data "ai_adventure\images;ai_adventure\images" --add-data "ai_adventure\data\species;ai_adventure\data\species" --add-data "ai_adventure\data\characters;ai_adventure\data\characters" --add-data "ai_adventure\data\templates;ai_adventure\data\templates" --add-data "ai_adventure\data\reagents;ai_adventure\data\reagents" --add-data "ai_adventure\data\tutorial;ai_adventure\data\tutorial" --add-data "ai_adventure\data\ideas;ai_adventure\data\ideas" --add-data "ai_adventure\audio\music_tracks;ai_adventure\audio\music_tracks" --add-data "ai_adventure\audio\sound_effects;ai_adventure\audio\sound_effects" --add-data "ai_adventure\audio\background_ambience_tracks;ai_adventure\audio\background_ambience_tracks" --icon "%APP_ICON%" --runtime-hook "%LIGHTWEIGHT_RUNTIME_HOOK%" --exclude-module "ai_adventure.audio.tts" --exclude-module "ai_adventure.audio.tts.tts_manager" --exclude-module "kokoro_onnx" --exclude-module "pykokoro" --exclude-module "onnxruntime" --exclude-module "soundfile" --exclude-module "edge_tts" --exclude-module "piper" --exclude-module "piper_tts" --exclude-module "pyttsx3" --exclude-module "espeakng_loader" --exclude-module "phonemizer" --exclude-module "language_tags" --collect-submodules "google.genai._gaos" --hidden-import "google.genai" --hidden-import "PySide6.QtCore" --hidden-import "PySide6.QtGui" --hidden-import "PySide6.QtWidgets" "%ENTRYPOINT%"

if errorlevel 1 (
    echo.
    echo Lightweight build failed.
    exit /b 1
)

"%PYTHON%" -m ai_adventure.app.build_support
if errorlevel 1 (
    echo ERROR: Failed to prepare the dist directory.
    exit /b 1
)

echo.
echo Lightweight build complete: "dist\%APP_NAME%.exe"
exit /b 0
