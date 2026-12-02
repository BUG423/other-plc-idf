#!/usr/bin/env python3
"""Repository entry for BESS captures and single-attempt command previews.

See ``python3 tools/bess_modbus.py --help``. No PLC policy is run here;
write defaults to offline preview. Network execution needs --execute.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from plc_idf.bess.modbus import main

if __name__ == '__main__':
    raise SystemExit(main())
