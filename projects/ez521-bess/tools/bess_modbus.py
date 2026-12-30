#!/usr/bin/env python3
"""Repository entry for BESS captures and single-attempt command previews.

See ``python3 tools/bess_modbus.py --help``. No PLC policy is run here;
write defaults to offline preview. Network execution needs --execute.
"""

# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
from ez521_bess.modbus import main

if __name__ == '__main__':
    raise SystemExit(main())
