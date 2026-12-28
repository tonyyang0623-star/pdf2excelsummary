"""PyInstaller entry point for pdf2excelsummary portable executable."""

from __future__ import annotations

import multiprocessing

from pdf2excelsummary.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
