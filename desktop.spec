# PyInstaller recipe for the Windows desktop app. Build with build.bat.
# Output: dist/Voiceover Studio/Voiceover Studio.exe (a folder, not a single file: the local
# engine's PyTorch runtime is several GB and unpacking that on every launch would be very slow).
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

datas = [("static", "static")]
binaries = []
hiddenimports = collect_submodules("uvicorn") + ["pkg_resources", "app.main"]

# Packages that load their own data files or submodules at run time.
for package in ("chatterbox", "perth", "s3tokenizer", "conformer", "librosa", "spacy_pkuseg", "pykakasi", "diffusers"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h

# Packages whose installed version is looked up at import time.
for dist in (
    "chatterbox-tts", "torch", "transformers", "tokenizers", "huggingface-hub", "safetensors",
    "tqdm", "regex", "requests", "packaging", "filelock", "numpy", "pyyaml",
):
    datas += copy_metadata(dist)

# The Intel GPU (xpu) runtime: PyTorch looks for these DLLs in <prefix>/Library/bin.
intel_runtime = Path(sys.prefix) / "Library" / "bin"
if intel_runtime.is_dir():
    for path in intel_runtime.rglob("*"):
        if path.is_file():
            datas.append((str(path), str(Path("Library/bin") / path.relative_to(intel_runtime).parent)))

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["gradio", "pytest", "IPython", "tkinter", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Voiceover Studio",
    console=False,
    icon="assets/icon.ico",
)
coll = COLLECT(exe, a.binaries, a.datas, name="Voiceover Studio")
