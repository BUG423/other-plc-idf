"""Target-independent atomic build metadata; no implicit device logging."""
from __future__ import annotations
import json
import os
from pathlib import Path
import tempfile

class ArtifactError(ValueError): pass

def write_record(path, record):
    """Atomically replace caller-selected JSON build metadata."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".plcidf-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
            stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return path

def read_record(path):
    value = json.loads(Path(path).read_text())
    if type(value) is not dict: raise ArtifactError("record must be an object")
    return value
