"""Keep SDK and private application imports separate in local tests."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools._project_paths import configure
configure()
