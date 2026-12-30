@echo off
setlocal

cd /d "%~dp0"

set "APP_NAME=AI Adventure"
set "ENTRYPOINT=main.py"
if not defined PYTHON set "PYTHON=%~dp0.venv\Scripts\python.exe"
set "PYGAME_HIDE_SUPPORT_PROMPT=1"
set "TTS_MODEL=ai_adventure\audio\tts\kokoro-v1.0.onnx"
if /i "%AI_ADVENTURE_KOKORO_PRECISION%"=="fp16" set "TTS_MODEL=ai_adventure\audio\tts\kokoro-v1.0.fp16.onnx"
set "TTS_VOICES=ai_adventure\audio\tts\voices-v1.0.bin"
set "APP_ICON=ai_adventure\data\app_icon.ico"
set "BUILD_METADATA=build\build-metadata\standard\build_metadata.json"

echo Building %APP_NAME% from "%CD%"
echo.

if not exist "%ENTRYPOINT%" (
    echo ERROR: Could not find "%ENTRYPOINT%".
    exit /b 1
)

if not exist "%PYTHON%" (
    echo ERROR: Could not find the build Python interpreter: "%PYTHON%"
    echo Create the project virtual environment or set PYTHON explicitly before building.
    exit /b 1
)

if not exist "%TTS_MODEL%" (
    echo ERROR: Missing Kokoro ONNX model: "%TTS_MODEL%"
    exit /b 1
)

if not exist "%TTS_VOICES%" (
    echo ERROR: Missing Kokoro voices file: "%TTS_VOICES%"
    exit /b 1
)

rem pygame and pygame-ce share an import namespace; remove the old provider first.
"%PYTHON%" -m pip show pygame >nul 2>&1
if not errorlevel 1 (
    "%PYTHON%" -m pip uninstall -y pygame
    if errorlevel 1 exit /b 1
    "%PYTHON%" -m pip install --force-reinstall --no-deps "pygame-ce==2.5.8"
    if errorlevel 1 exit /b 1
)

"%PYTHON%" -m pip install --disable-pip-version-check --no-input --quiet -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install requirements.txt.
    exit /b 1
)

"%PYTHON%" -m ai_adventure.app.build_support --stamp-build standard
if errorlevel 1 exit /b 1

"%PYTHON%" -m PyInstaller ^
    --log-level ERROR ^
    --noconfirm ^
    --noconsole ^
    --onefile ^
    --clean ^
    --windowed ^
    --name "%APP_NAME%" ^
    --add-data "%BUILD_METADATA%;ai_adventure" ^
    --add-data "ai_adventure\data\context;ai_adventure\data\context" ^
    --add-data "ai_adventure\data\species;ai_adventure\data\species" ^
    --add-data "ai_adventure\data\characters;ai_adventure\data\characters" ^
    --add-data "ai_adventure\data\templates;ai_adventure\data\templates" ^
    --add-data "ai_adventure\data\reagents;ai_adventure\data\reagents" ^
    --add-data "ai_adventure\data\tutorial;ai_adventure\data\tutorial" ^
    --add-data "ai_adventure\data\ideas;ai_adventure\data\ideas" ^
    --add-data "%APP_ICON%;ai_adventure\data" --add-data "ai_adventure\images;ai_adventure\images" ^
    --add-data "ai_adventure\audio\music_tracks;ai_adventure\audio\music_tracks" ^
    --add-data "ai_adventure\audio\sound_effects;ai_adventure\audio\sound_effects" ^
    --add-data "ai_adventure\audio\background_ambience_tracks;ai_adventure\audio\background_ambience_tracks" ^
    --add-data "ai_adventure\audio\voice_previews;ai_adventure\audio\voice_previews" ^
    --add-data "%TTS_MODEL%;ai_adventure\audio\tts" ^
    --add-data "%TTS_VOICES%;ai_adventure\audio\tts" ^
    --icon "%APP_ICON%" ^
    --collect-all "kokoro_onnx" ^
    --collect-all "pykokoro" ^
    --collect-all "kokorog2p" ^
    --collect-all "en_core_web_sm" ^
    --collect-all "language_tags" ^
    --collect-all "espeakng_loader" ^
    --collect-all "onnxruntime" ^
    --collect-all "soundfile" ^
    --collect-data "pocketsphinx" ^
    --hidden-import "ai_adventure.audio.tts.tts_manager" ^
    --collect-submodules "google.genai._gaos" --hidden-import "google.genai" ^
    --hidden-import "PySide6.QtCore" ^
    --hidden-import "PySide6.QtGui" ^
    --hidden-import "PySide6.QtWidgets" ^
    "%ENTRYPOINT%"

if errorlevel 1 (
    echo.
    echo Build failed.
    exit /b 1
)

"%PYTHON%" -m ai_adventure.app.build_support
if errorlevel 1 (
    echo ERROR: Failed to prepare the dist directory.
    exit /b 1
)

echo.
echo Build complete: "dist\%APP_NAME%.exe"
powershell -c "[System.Media.SystemSounds]::Asterisk.Play()"
exit /b 0
