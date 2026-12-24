# Builds dist/Halo with PyInstaller. Run it through build.ps1.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata

ROOT = Path(SPECPATH).parent
page = ROOT / "src/halo/ui/web/page"
datas = [(str(page), "halo/ui/web/page")]
datas += copy_metadata("halo") + copy_metadata("keyring") + copy_metadata("onnx-asr")
binaries, hidden = [], ["keyring.backends.Windows", "comtypes.stream"]
for package in ("onnx_asr", "piper_tts"):
    more_datas, more_binaries, more_hidden = collect_all(package)
    datas += more_datas
    binaries += more_binaries
    hidden += more_hidden

analysis = Analysis(
    [str(ROOT / "installer/start.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["tkinter", "faster_whisper", "ctranslate2", "torch", "pytest", "mypy", "PIL"],
)
bundle = PYZ(analysis.pure)
program = EXE(
    bundle,
    analysis.scripts,
    exclude_binaries=True,
    name="Halo",
    console=False,
    upx=False,
    icon=str(ROOT / "build/halo.ico"),
    version=str(ROOT / "build/version.txt"),
)
COLLECT(program, analysis.binaries, analysis.datas, name="Halo", upx=False)
