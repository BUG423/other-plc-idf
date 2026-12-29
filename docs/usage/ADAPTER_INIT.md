# 创建项目自有目标

如果需要在接入编译器或控制器前编写 ST、查看梯形图和规划部署，可用 `--target` 创建一个带适配器入口的独立工程。下面的 `line-a` 是示例工程自定的目标标识。初始化不安装工具，也不连接设备。

## 第一次打开工程

在 SDK 仓库中，私有工程统一放在 Git 忽略的 `projects/` 下。也可以将路径换成仓库外的新目录。

```sh
plcidf init projects/sorting_demo --target line-a --cycle-ms 20
plcidf -C projects/sorting_demo check --json
plcidf -C projects/sorting_demo targets --json
plcidf -C projects/sorting_demo deploy --json
plcidf -C projects/sorting_demo watch --json
plcidf -C projects/sorting_demo dev
```

最后一条命令启动本地离线编辑器。打开终端给出的地址，在 ST 和梯形图中查看 `ACTIVE := ENABLE` 及两条条件赋值。按 Ctrl+C 结束编辑会话。这个目标默认不运行代码，不会产生实时读数。

- 目录须为新目录或空目录。已有文件、隐藏文件、子目录或作为目标目录的符号链接都会被拒绝。初始化不会覆盖已有文件。
- 名称默认取目录名。目录名含中文或空格时，可加 `--name sorting_demo`。工程名和目标标识以英文字母或下划线开头，后面可用英文字母、数字、下划线、点和连字符。
- `--cycle-ms` 接受 1 到 1000 的整数，默认 20。实际任务周期和调度能力需在目标侧验证。
- `new` 与 `init` 等效。省略 `--target` 或指定 `open-linux` 会创建本机内存运行工程。`--template` 只用于该本机目标。

## 在本机逐步检查输出

没有厂商软件或设备时，可以用本机 MatIEC 编译兼容的 ST，按工程的 `scenarios.json` 回放输入。已有工具链时跳过第一条安装命令。

```sh
plcidf toolchain --install
plcidf -C projects/sorting_demo dev --verify
```

在编辑器中逐帧查看以下五次连续扫描。每帧的 `inputs` 提供测试输入，`expect` 指定该次扫描结束时的两项预期输出。

| 扫描 | ENABLE | VALUE_IN | ACTIVE | VALUE_OUT | 检查点 |
| --- | --- | ---: | --- | ---: | --- |
| 1 | FALSE | 5 | FALSE | 0 | 初始未使能 |
| 2 | TRUE | 12 | TRUE | 12 | 使能透传 |
| 3 | TRUE | -32768 | TRUE | -32768 | INT 下限 |
| 4 | FALSE | 32767 | FALSE | 0 | 取消使能，上一帧的值被清除 |
| 5 | TRUE | 32767 | TRUE | 32767 | 恢复透传，取 INT 上限 |

`dev --verify` 在独立目录内使用本机工具链，不调用目标适配器，不接触设备。结果仅证明这份 ST 在本机运行时对这些输入的表现。它不验证厂商指令、目标调度、硬件点位或设备上的程序版本。需求变化时同步更新 ST、接口和预期结果。若工程含本机编译器无法处理的语法，仍可用 `dev` 离线编辑。

## 先核对这五个文件

| 文件 | 用途 |
| --- | --- |
| `main.st` | 有注释的周期程序。使能时将当前 `VALUE_IN` 送到 `VALUE_OUT`，未使能时清零。`ACTIVE` 始终跟随 `ENABLE`。所有变量都不保持，未绑定物理地址。 |
| `scenarios.json` | 用于本机回放的验收场景，含五次扫描和十项输出断言。 |
| `plcidf.json` | schema 3 清单，指定源码、周期、两路输入和两路输出的类型、目标标识、操作及构建目录。改动周期或接口时同步修改 ST。 |
| `target/adapter.py` | 六个动作共用的 Python 入口。模板不访问设备，不生成成功确认或样本。 |
| `README.md` | 在工程内可直接使用的命令和接入步骤。 |

`check` 校验清单和路径，计算清单、ST 和适配器的摘要。它不编译 ST，也不执行场景。`targets` 输出的 `project.scaffold=true` 表示这是初始模板。`can_preview_deploy=true` 和 `monitor_declared=true` 只说明有相应入口。

`doctor`、`build`、`flash`、`run`、`stop`、`monitor` 默认只预览请求。`deploy` 预览构建、下载和启动三步，`watch` 预览只读监控。上述预览均不加载适配器。

在未修改的模板上给六个单步命令加 `--execute`，子进程会返回 `ok=false`、`status="unsupported"`、`device_access=false`，命令以非零状态退出。`executed=true` 表示已调用适配器。`deploy --execute` 会创建本次的本地构建目录，首步返回未实现后即停止，没有下载或启动。

## 从检查本机工具开始

先在项目里核实一个只查询版本的本机工具命令。下面示例展示如何在 `execute` 的默认拒绝分支前加入 `doctor`。请把路径和版本参数换成项目中已经核实的值。若工具查询版本时也会连接设备，请勿套用此例。

```python
if operation == "doctor":
    import subprocess

    try:
        check = subprocess.run(
            ["/absolute/path/to/compiler", "--version"],
            cwd=request["project_dir"], capture_output=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "status": "failed", "device_access": False, "error": str(exc)}
    return {"ok": True, "status": "completed", "device_access": False,
            "version_output": check.stdout.decode("utf-8", "replace").strip()}
```

仅保留已实现的 `target.operations`，至少一项。如果只接入了上述查询，将它改为 `["doctor"]`，并删除 `target.scaffold`。`scaffold` 只标识初始模板，删除标记不会实现任何动作。再次运行 `targets --json` 应看到缺少的部署步骤。检查默认预览后，仅对已审查过的工程用 `doctor --execute --json` 验证本机工具。适配器进程有当前用户的权限，请勿将请求参数拼成 shell 命令。

后续按已确认的接口逐项增加操作。每次调用都需设超时，写入结果无法核实时报告 `unknown`。完整应用、部署身份与下载启动确认见[应用部署流程](ADAPTER_WORKFLOW.md)，请求字段见[目标适配器契约](../architecture.md#目标适配器契约)。

`dev --execute` 和 `watch --execute` 只轮询已接入的只读 `monitor`。实时梯形图需要可核实的运行会话、源码和样本。只有接口数据时可按[只读监视说明](WATCH.md)使用 `watch --interfaces` 预览，核实适配器后再加 `--execute`。该模式明确标记来源未验证，不在逻辑图上推断执行状态。
