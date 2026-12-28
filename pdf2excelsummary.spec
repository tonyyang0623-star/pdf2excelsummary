# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building the standalone Windows portable pdf2excelsummary app."""

from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).resolve()

# Fail fast if RapidOCR Traditional Chinese ONNX models have not been pre-warmed.
import rapidocr  # noqa: E402

_rapidocr_models_dir = Path(rapidocr.__file__).resolve().parent / "models"
_onnx_files = list(_rapidocr_models_dir.glob("*.onnx")) if _rapidocr_models_dir.is_dir() else []
if not _onnx_files:
    raise SystemExit(
        f"[ERROR] RapidOCR models directory has no .onnx files: {_rapidocr_models_dir}\n"
        "Please pre-warm RapidOCR models before running PyInstaller."
    )
print(
    f"[spec] Bundling {len(_onnx_files)} RapidOCR ONNX model(s): "
    + ", ".join(p.name for p in sorted(_onnx_files))
)

datas = [
    (str(PROJECT_ROOT / "pdf2excelsummary" / "static"), "pdf2excelsummary/static"),
]
binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "multipart",
    "python_multipart",
    "cv2",
    "pyclipper",
    "shapely",
    "omegaconf",
    "yaml",
    "colorlog",
    "truststore",
    "httpx",
    "httpcore",
    "anyio._backends._asyncio",
    "rapidocr.inference_engine.onnxruntime",
    "pdf2excelsummary.server",
]

for pkg in ("rapidocr", "onnxruntime", "pymupdf"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

datas += collect_data_files("certifi")

for pkg in ("uvicorn", "fastapi", "starlette", "pydantic", "anyio", "openpyxl", "openai"):
    hiddenimports += collect_submodules(pkg)

excludes = [
    "tkinter",
    "_tkinter",
    "matplotlib",
    "pytest",
    "IPython",
    "jupyter",
    "notebook",
    "scipy",
    "torch",
    "tensorflow",
    "paddle",
    "openvino",
    "MNN",
    "tensorrt",
    "PyQt5",
    "PyQt6",
    "PySide6",
    "pymupdf4llm",
    "pymupdf_layout",
    "networkx",
]

a = Analysis(
    [str(PROJECT_ROOT / "scripts" / "portable_launcher.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pdf2excelsummary",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="pdf2excelsummary",
)
