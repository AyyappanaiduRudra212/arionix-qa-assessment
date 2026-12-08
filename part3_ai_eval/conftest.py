"""Makes the Part 3 modules (judge, rules, evaluate) importable as top-level."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
