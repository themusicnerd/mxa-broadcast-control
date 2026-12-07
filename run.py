"""Entry point for PyInstaller builds and `python run.py`."""
import sys

from mxa_control.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
