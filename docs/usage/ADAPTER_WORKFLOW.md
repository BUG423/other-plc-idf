# 用工程适配器部署一次完整应用

`plcidf deploy` 从当前工程的 `plcidf.json` 读取目标。本文适用于 `schema_version = 3` 的项目自有适配器。编译器、应用封装、下载通道和设备确认方式由目标工程实现。公共 SDK 负责按序调用和核对交接信息。

## 从预览开始

在工程根目录执行以下命令。预览只读取工程文件，检查目标能力和参数，不加载适配器代码，不创建构建目录，不访问设备。

```sh
plcidf check --json
plcidf deploy --json
plcidf deploy --no-start --json
```

默认要求 `target.operations` 同时声明 `build`、`flash` 和 `run`。使用 `--no-start` 时只要求前两项，SDK 不发送启动请求。目标自身在下载后是否自动启动须按该目标另行确认。新建骨架能预览，尚未接入编译器时实际构建返回 `unsupported`。

仅对已审查过的受信工程使用 `--execute`。适配器在单独的 Python 进程中运行，拥有当前用户权限，可能写入设备。请先确认目标和实际连接。以下命令会真的执行。

```sh
plcidf deploy --execute --no-start --timeout 60 --json
```

需要同时启动时，去掉 `--no-start`。每次执行都重新构建，包括前一次仅下载、此次想启动的情形。若只想单独启动，先按该工程的单步 `run` 契约核对已部署应用。

`--timeout` 的单位是秒，取值大于 0 且不超过 600，默认每步 60。可用 `--options FILE` 提供分步 JSON 选项。每组仅传递给对应动作，组内的业务键由工程定义。

```json
{
  "build": {"configuration": "release"},
  "flash": {"link": "fixture"},
  "run": {"link": "fixture"}
}
```

使用 `--no-start` 时需省略整个 `run` 组选项。使用 `--watch` 时可另设 `monitor` 组，单独传给只读监视操作。部署步骤的预览和执行报告只保留摘要，省略原始选项、适配器输出与标准错误。单步命令仍可能返回原始请求，避免在选项中放入凭据。

构建、下载、启动的选项不能覆盖 SDK 的身份或路径字段。保留键为 `deployment`、`deployment_id`、`candidate`、`manifest`、`manifest_path`、`run_id`、`target_id`、`build_dir`、`source`、`source_sha256` 和 `application_sha256`。子进程请求上限为 1 MiB，部署选项序列化后最多 960 KiB，为路径和交接信息留出空间。

## 适配器如何交接

入口为 `execute(operation, request) -> dict`。SDK 每步重新调用工程适配器，不能依赖上一进程的内存。原有 `project_dir`、`source`、`target_id` 和 `build_dir` 仍在 `request` 中。只在实际部署时，由 SDK 向本步的 `request["options"]["deployment"]` 加入下列信息。

| 键 | 含义 |
| --- | --- |
| `id` | 本次执行生成的随机标识，不能用作设备运行会话 ID |
| `directory` | SDK 在工程构建目录内新建的专属绝对目录 |
| `source_sha256` | `source` 原文件字节的 SHA-256 小写十六进制，不去 BOM，不转换 CRLF |
| `candidate` | SDK 核对通过的应用信息，仅供下载和启动使用 |

### 1. 构建

构建器应核对实际输入，调用目标工具，把完整应用写入本次 `directory`。成功时返回 `ok=true`、`status="built"`、`device_access=false` 和 `candidate`。应用对象恰含以下五项。

| 键 | 取值 |
| --- | --- |
| `kind` | 固定为 `"application"` |
| `path` | 相对 `project_dir` 的文件路径，使用正斜杠，位于本次 `directory` 下 |
| `sha256` | 应用文件原始字节的 SHA-256 小写十六进制 |
| `target_id` | 实际编译目标，与工程声明一致 |
| `source_sha256` | 实际编译源码的摘要，与本次请求一致 |

SDK 核对声明的主源码、工程清单、适配器文件和应用摘要，并在步骤交界处复查。拒绝旧目录、符号链接、硬链接、空文件、常见对象文件和静态库。也会检查 ELF 可重定位对象和常见 SDK 构建清单，防止改名为 `.bin` 后误传。SDK 无法通用地识别厂商封装、递归核实所有额外构建输入或证明目标 ABI 正确。这些检查须由受信的项目构建器完成。

### 2. 下载与启动

两步均应使用交接的同一应用。适配器自行核对设备身份、应用和操作结果，确认后填写以下响应。不要用请求中的预期值直接构造成功结果。

| 字段 | 下载 | 启动 |
| --- | --- | --- |
| `ok`、`confirmed` | 两者均为布尔真 | 两者均为布尔真 |
| `operation` | `flash` | `run` |
| `status` | `flashed` | `running` |
| `device_access` | 是否访问了设备，布尔值 | 是否访问了设备，布尔值 |
| `deployment_id` | 本次部署 ID | 同一部署 ID |
| `target_id` | 已确认目标 ID | 同一目标 ID |
| `application_sha256` | 已确认下载应用的摘要 | 已确认运行应用的摘要 |

成功响应可省略 `request_outcome`，如提供则须为 `"confirmed"`。启动可另报设备或适配器实际识别的 `run_id`，为 1 至 128 个可打印字符且不能全为空白。普通部署允许无会话 ID。SDK 仅在启动确认后把有效 ID 提升到顶层，供后续只读监视使用。监视 ST 文本使用的归一化源码摘要与上述原文件摘要应分别核对。

单独写入寄存器、传输字节、发出启动指令或进程正常退出，都不足以确认以上动作。适配器无法核实时应返回 `ok=false`、`status="unknown"` 和已知的错误信息。

## 一次部署后直接查看梯形图

已接入完整部署和只读观测的工程可用 `plcidf deploy --watch` 先预览四个步骤。确认工程和目标无误后，`plcidf deploy --execute --watch` 会真的构建、下装并请求启动。此模式先检查信号定义、`monitor` 声明和本机端口可用性。不能与 `--no-start` 同用。`--sample-ms` 为监视间隔，范围 100 至 10000 ms。单次只读请求超时取 `--timeout` 与 30 秒中的较小值。

启动回执必须提供本次真实 `run_id`。SDK 将其和 `deployment_id`、`application_sha256` 放入每次只读请求的 `options`。除[基本采样契约](WATCH.md)外，`monitor` 返回对象顶层还须报告实际读到的 `target_id` 和 `application_sha256`。不能仅照抄请求。`sample.run_id` 要与已确认会话一致，`sample.source_sha256` 按去除 UTF-8 BOM 并统一为 LF 的 ST 文本计算。构建交接仍按原始文件字节核对。

首帧无法绑定时，命令返回 `monitor-unavailable`，`deployment` 保留已完成步骤的结果。后续样本失效时窗口会撤去实时值。没有这些身份信息时，可使用 `watch --interfaces --execute` 单独观察适配器提供的接口。关闭监视不会停止控制器，也不会重发下装或启动指令。

## 读报告

- `steps` 按执行顺序保留每步报告。成功下载且未要求启动时总状态为 `flashed`，确认启动后为 `running`。
- `device_access` 汇总各步是否访问设备。已知有访问时为真，访问情况不明时可能为 `"unknown"`。各步结果和总状态要分别看。
- 超时、身份冲突、缺少确认或文件被替换时，流程停止并报告 `unknown`。不会自动重试或回滚。结束本机进程无法撤销已发出的设备请求，再操作前应通过目标专用方式核实现场状态。
- `evidence="adapter_report"`、`hardware_verified=false` 表示设备结果来自适配器声明。公共 SDK 的测试使用本机文件模拟目标和真实子进程，没有连接硬件。
