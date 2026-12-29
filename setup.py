"""Package existing runtime assets without maintaining a second source copy.

Only neutral local templates and the compiler bootstrap are included. Device
adapters and site applications are never runtime assets of the public SDK.
"""

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


ASSETS = (
    "examples/open_linux/counter/main.st",
    "examples/open_linux/motor/main.st",
    "examples/open_linux/motor/plcidf.json",
    "examples/open_linux/motor/scenarios.json",
    "examples/open_linux/motor/README.md",
    "examples/open_linux/motor/AGENTS.md",
    "examples/open_linux/structured/main.st",
    "examples/open_linux/structured/plcidf.json",
    "examples/open_linux/structured/scenarios.json",
    "examples/open_linux/structured/README.md",
    "examples/open_linux/structured/AGENTS.md",
    "examples/open_linux/bindings/main.st",
    "examples/open_linux/bindings/plcidf.json",
    "examples/open_linux/bindings/scenarios.json",
    "examples/open_linux/bindings/README.md",
    "examples/open_linux/bindings/AGENTS.md",
    "examples/open_linux/analog_hysteresis/main.st",
    "examples/open_linux/analog_hysteresis/plcidf.json",
    "examples/open_linux/analog_hysteresis/scenarios.json",
    "examples/open_linux/analog_hysteresis/README.md",
    "examples/open_linux/analog_hysteresis/AGENTS.md",
    "examples/open_linux/boolean_ladder/main.st",
    "tools/bootstrap_open_linux.py",
)

ROOT = Path(__file__).resolve().parent


class BuildPyWithAssets(build_py):
    def run(self):
        super().run()
        for relative in ASSETS:
            target = Path(self.build_lib) / "plc_idf" / "_resources" / relative
            self.mkpath(str(target.parent))
            self.copy_file(str(ROOT / relative), str(target))

    def get_outputs(self, include_bytecode=1):
        return super().get_outputs(include_bytecode) + [
            str(Path(self.build_lib) / "plc_idf" / "_resources" / relative)
            for relative in ASSETS
        ]


setup(cmdclass={"build_py": BuildPyWithAssets})
