"""Create a single application-owned schema3 adapter project, entirely offline.

The starter contains a typed, editable IEC example, an offline replay scenario
and six inert preview routes. It never probes for tools, imports project code or claims a compiler,
transport, device or working controller. A real adapter belongs to the new
application and is supplied by its owner.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..project import check_project
from ..project_adapter import NAME


_OPERATIONS = ("doctor", "build", "flash", "run", "stop", "monitor")
_ST = """(* 逻辑信号示例。周期 {cycle_ms} ms，无物理地址，所有变量均不保持。
   ENABLE 和 ACTIVE 初值为 FALSE。VALUE_IN 和 VALUE_OUT 为无量纲计数，
   范围 -32768..32767，初值为 0。实际任务周期及点位由目标工程验证。 *)
PROGRAM MAIN
VAR_INPUT
    ENABLE : BOOL := FALSE;
    VALUE_IN : INT := 0;
END_VAR
VAR_OUTPUT
    ACTIVE : BOOL := FALSE;
    VALUE_OUT : INT := 0;
END_VAR

(* 每次扫描只使用本次输入。未使能时输出清零，重新使能即透传当前值。 *)
ACTIVE := ENABLE;
IF ENABLE THEN
    VALUE_OUT := VALUE_IN;
ELSE
    VALUE_OUT := 0;
END_IF;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#{cycle_ms}ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""

_SCENARIOS = """{
  "schema": "plcidf.scenarios.v1",
  "scenarios": [
    {
      "name": "enable_clear_and_resume_at_int_limits",
      "steps": [
        {"scans": 1, "inputs": {"ENABLE": false, "VALUE_IN": 5}, "expect": {"ACTIVE": false, "VALUE_OUT": 0}},
        {"scans": 1, "inputs": {"ENABLE": true, "VALUE_IN": 12}, "expect": {"ACTIVE": true, "VALUE_OUT": 12}},
        {"scans": 1, "inputs": {"ENABLE": true, "VALUE_IN": -32768}, "expect": {"ACTIVE": true, "VALUE_OUT": -32768}},
        {"scans": 1, "inputs": {"ENABLE": false, "VALUE_IN": 32767}, "expect": {"ACTIVE": false, "VALUE_OUT": 0}},
        {"scans": 1, "inputs": {"ENABLE": true, "VALUE_IN": 32767}, "expect": {"ACTIVE": true, "VALUE_OUT": 32767}}
      ]
    }
  ]
}
"""

_ADAPTER = '''"""本工程的目标适配器。模板不调用工具、打开端口或生成设备数据。

SDK 仅在明确执行时调用 execute。只接入已核实的本机工具和目标协议。
实际接入后，请在 plcidf.json 中删除 target.scaffold 与未实现的操作名。
"""


def execute(operation: str, request: dict) -> dict:
    """处理一次 plcidf.adapter-request.v1 请求，返回含布尔 ok 的字典。

    operation 是 doctor、build、flash、run、stop 或 monitor。
    request 提供 project_dir、manifest_path、source、build_dir、target_id
    和 options。监视必须遵守 read_only，设备操作需设置明确超时。
    模板没有任何设备副作用，所有请求统一报告 unsupported。
    """
    # 在此按 operation 分派受信实现。只读监视不得写入或改变 CPU 状态。
    # deploy 的多步身份保存在 request["options"]["deployment"]。
    # 远端结果无法确认时需报告 unknown，不可重试或虚构确认。
    return {
        "ok": False,
        "status": "unsupported",
        "operation": operation,
        "target_id": request["target_id"],
        "device_access": False,
        "read_only": operation == "monitor",
        "error": "尚未接入目标工具。请按本工程 README.md 实现 target/adapter.py。",
    }
'''

_GUIDE = """# {name}

这是 `{target}` 的独立 PLC-IDF 工程，初始周期为 {cycle_ms} ms。保留一个工程根目录，源码、目标工具配置和设备资料都放在这里。请使用创建本工程时选定的 PLC-IDF 环境。

## 先在本目录离线体验

```sh
plcidf check --json
plcidf targets --json
plcidf deploy --json
plcidf watch --json
plcidf dev
```

最后一条命令打开本地离线编辑器，可在 ST 与梯形图中查看 `main.st`，按 Ctrl+C 结束。

## 用本机 MatIEC 验证五次扫描

已有本机工具链时，在本目录运行 `plcidf dev --verify`。若尚未安装，可先用 `plcidf toolchain --install` 安装本机工具链。

`scenarios.json` 给出五组输入和预期输出。依次检查未使能、透传 12、透传 INT 下限、取消使能清零及重新使能透传上限。预期 `VALUE_OUT` 依次为 0、12、-32768、0、32767，`ACTIVE` 始终跟随 `ENABLE`。

该模式在隔离目录编译和回放本机兼容的 ST，不加载目标适配器，不访问设备。回放值来自本机内存。厂商专有指令、设备任务调度和物理 I/O 需另行验证。修改业务需求时同步更新验收场景。

## 接入自己的目标

1. 在 `plcidf.json` 中核对 `task.cycle_ms` 和 `signals`，同步修改 ST 任务声明和接口。按目标编译器要求处理任务配置。
2. 在 `target/adapter.py` 中实现 `execute(operation, request)`。先测试 `doctor` 与 `build`。调用固定路径的受信工具，分开传参，设置超时，检查返回码和产物身份。不要把选项拼成 shell 命令。
3. 仅保留已实现的 `target.operations`，至少保留一项。接入后删除 `target.scaffold` 标记。再用 `plcidf targets --json` 和各动作的默认预览检查实际声明。
4. 分别核实下载、启动、停止和只读监控。监控只读设备，不能下发控制或改变 CPU 状态。无法确认写入结果时报告 `unknown`。

目前 doctor、build、flash、run、stop、monitor 都只提供预览入口。加 `--execute` 调用原始模板会返回 `ok=false`、`status=unsupported`，没有设备访问。部署执行在构建失败后停止。

接入受信工具请参见 SDK 的 `docs/usage/ADAPTER_INIT.md`。完整应用交接和执行确认见 `docs/usage/ADAPTER_WORKFLOW.md`，只读样本格式见 `docs/usage/WATCH.md`。
"""


def create_adapter_project(path: str | Path, *, target: str, name: str | None = None,
                           cycle_ms: int = 20) -> dict:
    """Create an inert schema3 application at a new or empty directory.

    target is the project-owned target ID. name defaults to the directory
    name. cycle_ms is an integer period in milliseconds (1..1000). Return
    the offline project check with absolute root, target, operation names
    and explicit scaffold status. Invalid arguments raise ValueError and
    existing content raises FileExistsError. Filesystem errors propagate.
    Never overwrite a file, load the adapter or contact any device.
    """
    if not isinstance(target, str) or not NAME.fullmatch(target) or target == "open-linux":
        raise ValueError("expected a project-owned target ID, use the local template for open-linux")
    if type(cycle_ms) is not int or not 1 <= cycle_ms <= 1000:
        raise ValueError("cycle_ms must be an integer in 1..1000")
    root = Path(path).expanduser()
    if root.is_symlink() or root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise FileExistsError(f"choose a new or empty project directory: {root}")
    root = root.resolve()
    name = root.name if name is None else name
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("project name must match [A-Za-z_][A-Za-z_0-9.-]*")
    manifest = {
        "schema_version": 3,
        "name": name,
        "source": "main.st",
        "task": {"cycle_ms": cycle_ms},
        "signals": {"inputs": {"ENABLE": "BOOL", "VALUE_IN": "INT"},
                    "outputs": {"ACTIVE": "BOOL", "VALUE_OUT": "INT"}},
        "target": {"id": target, "adapter": "target/adapter.py",
                   "operations": list(_OPERATIONS), "scaffold": True},
        "build": {"directory": "build"},
    }
    metadata = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if len(metadata.encode()) > 1024 * 1024:
        raise ValueError("project manifest exceeds 1 MiB")
    # Exclusive creation also protects against a file appearing after the
    # emptiness check. Publish the manifest last to avoid a half-ready project.
    files = {"main.st": _ST.format(cycle_ms=cycle_ms),
             "scenarios.json": _SCENARIOS,
             "target/adapter.py": _ADAPTER,
             "README.md": _GUIDE.format(name=name, target=target, cycle_ms=cycle_ms),
             "plcidf.json": metadata}
    root.mkdir(parents=True, exist_ok=True)
    (root / "target").mkdir()
    for relative, text in files.items():
        with (root / relative).open("x", encoding="utf-8", newline="\n") as output:
            output.write(text)
    return {**check_project(root).as_dict(), "status": "created", "target": target,
            "name": name, "cycle_ms": cycle_ms, "scaffold": True,
            "operations": list(_OPERATIONS), "implemented_operations": []}
