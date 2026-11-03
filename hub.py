#!/usr/bin/env python3
"""自媒体自动化中台入口。用法见 README。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_hub.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
