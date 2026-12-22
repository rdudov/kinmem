"""The harness is run from `benchmark/`; make it importable when pytest starts elsewhere."""

import sys
from pathlib import Path

BENCHMARK = Path(__file__).resolve().parents[1]
if str(BENCHMARK) not in sys.path:
    sys.path.insert(0, str(BENCHMARK))
