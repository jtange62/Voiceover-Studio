# PyInstaller recipe for the Windows desktop app. Build with build.bat.
# Output: dist/Voiceover Studio/Voiceover Studio.exe (a folder, not a single file).
#
# Two shapes, chosen by the VOICEOVER_BUNDLE environment variable:
#   lite (default)  The app and the ElevenLabs engine only. The offline engine (PyTorch, several
#                   GB) is not inside; the app installs it on demand with the bundled uv.
#   full            Everything inside, as one multi-GB folder. Needs `uv sync --extra local`.
import os
import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

FULL = os.environ.get("VOICEOVER_BUNDLE", "lite").lower() == "full"

datas = [
    ("static", "static"),
    # Run by the add-on's own Python, so they must exist as plain files.
    ("app/engines/local_worker.py", "worker"),
    ("app/local-constraints.txt", "worker"),
]
binaries = []
hiddenimports = collect_submodules("uvicorn") + ["app.main"]
excludes = ["gradio", "pytest", "IPython", "tkinter", "PyInstaller"]

if FULL:
    hiddenimports += ["pkg_resources"]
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
else:
    # Keep the offline engine's libraries out even though the build environment has them.
    excludes += [
        "torch", "torchaudio", "chatterbox", "transformers", "diffusers", "librosa", "numba", "llvmlite",
        "scipy", "sklearn", "onnx", "perth", "s3tokenizer", "conformer", "spacy_pkuseg", "pykakasi",
        "safetensors", "tokenizers", "huggingface_hub", "sympy", "pandas", "matplotlib", "pkg_resources", "setuptools",
    ]
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv was not found on PATH; it is bundled so the app can install the offline engine.")
    binaries.append((uv, "bin"))

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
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
