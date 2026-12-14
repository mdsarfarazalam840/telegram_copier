#!/usr/bin/env python
"""Panel entrypoint for the Telegram copier Option B service.

This file exists for hosts/panels that start a single ``main.py`` from the
repo root (for example Parkervcp/yolks-style panels that run
``/usr/local/bin/python /home/container/main.py``). It imports and runs the
real entrypoint in ``service/main.py`` without duplicating any logic.

Direct usage still works too::

    python service/main.py
"""

from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[0]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from service.main import main

if __name__ == "__main__":
    main()
