"""Internal isolated runner for explicitly executed, trusted project adapters."""
from __future__ import annotations
from contextlib import redirect_stdout
import importlib.util
import json
from pathlib import Path
import sys


def main():
    """Read one SDK request, run the adapter once, return one JSON document."""
    try:
        if len(sys.argv) != 2:
            raise ValueError("one adapter path is required")
        request_raw = sys.stdin.read(1024 * 1024 + 1)
        if len(request_raw) > 1024 * 1024:
            raise ValueError("adapter request exceeds1MiB")
        request = json.loads(request_raw)
        if type(request) is not dict or request.get("execute") is not True:
            raise ValueError("runner requires explicit execute")
        adapter = Path(sys.argv[1]).resolve()
        root = Path(request["project_dir"]).resolve()
        if not adapter.is_relative_to(root):
            raise ValueError("adapter escapes project")
        sys.path.insert(0, str(root))
        with redirect_stdout(sys.stderr):
            spec = importlib.util.spec_from_file_location("_plcidf_project_adapter", adapter)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            result = module.execute(request["operation"], request)
        if type(result) is not dict or type(result.get("ok")) is not bool:
            raise ValueError("adapter execute must return dict with boolean ok")
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result["ok"] else 1
    except (Exception, KeyboardInterrupt) as error:
        print(json.dumps({"ok": False, "status": "unknown", "request_outcome": "unknown",
                          "error": str(error), "automatic_retries": 0}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
