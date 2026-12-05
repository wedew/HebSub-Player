# PyInstaller spec: two programs in one folder, sharing one _internal folder.
#   HebSubPlayer.exe  - the player (PySide6 + libmpv), no console window
#   hebsub-core.exe   - the subtitle service the player starts and talks to over HTTP
# Build with scripts\build_installer.ps1, which also adds the native tools and licences.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
ICON = str(ROOT / "windows-player" / "hebsub_player" / "assets" / "icon.ico")

# --- core service -------------------------------------------------------------
core_datas, core_binaries, core_hidden = [], [], []
# Packages that load data files or plug-ins at run time, which PyInstaller cannot see.
for package in ("guessit", "babelfish", "rebulk", "faster_whisper", "ctranslate2", "onnxruntime", "ffsubsync"):
    datas, binaries, hidden = collect_all(package)
    core_datas += datas
    core_binaries += binaries
    core_hidden += hidden
core_hidden += collect_submodules("uvicorn") + ["webrtcvad", "auditok", "av", "pysubs2", "srt"]
for dist in ("babelfish", "guessit", "ffsubsync"):
    core_datas += copy_metadata(dist)

core = Analysis(
    [str(ROOT / "packaging" / "run_core.py")],
    pathex=[str(ROOT / "core")],
    datas=core_datas, binaries=core_binaries, hiddenimports=core_hidden,
    # The service has no UI; torch is an optional ffsubsync extra that is not used.
    excludes=["PySide6", "shiboken6", "tkinter", "torch", "matplotlib", "pytest", "IPython"],
)

# --- player -------------------------------------------------------------------
player = Analysis(
    [str(ROOT / "packaging" / "run_player.py")],
    pathex=[str(ROOT / "windows-player")],
    datas=collect_data_files("hebsub_player"),
    # The player must not contain the pipeline: it only talks to the service over HTTP.
    excludes=["hebsub_core", "tkinter", "numpy", "pytest", "IPython",
              "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtPdf", "PySide6.QtMultimedia"],
)

core_exe = EXE(PYZ(core.pure), core.scripts, exclude_binaries=True, name="hebsub-core",
               console=True, icon=ICON, upx=False)
player_exe = EXE(PYZ(player.pure), player.scripts, exclude_binaries=True, name="HebSubPlayer",
                 console=False, icon=ICON, upx=False)

COLLECT(player_exe, core_exe,
        player.binaries + core.binaries, player.datas + core.datas,
        name="HebSubPlayer", upx=False)
