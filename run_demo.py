#!/usr/bin/env python3
"""
run_demo.py: the consoleUI demo.

    python run_demo.py

Everything lives in the ``demo`` package beside this file; this launcher only
calls ``demo.main()``. The file name carries the major and minor version the
demo was made for. 
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

if __name__ == "__main__":
    from demo import main

    main(prog=Path(__file__).name)
