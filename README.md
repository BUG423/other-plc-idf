# ⚡ PLC-IDF

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS%20%7C%20WSL2-orange?logo=linux&logoColor=white)](https://www.kernel.org/)
[![ST](https://img.shields.io/badge/Language-Structured%20Text-blue)](docs/architecture.md)
[![CI](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml/badge.svg?branch=main)](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml)
[![License](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-red)](LICENSE)

参考 ESP-IDF 的 PLC 开发框架，在 Linux / macOS / WSL 中双向编辑 ST 与梯形图，编译并通过接口值、执行轨迹和时序图观察程序运行。内置本地流程不依赖厂商软件。

---

## 🧭 架构与工作流

```mermaid
flowchart LR
    DEV[开发者 / 终端 AI] --> APP[独立应用项目\nST + 项目清单 + 需求场景]
    APP <--> EDIT[ST 与梯形图双向编辑]
    APP --> CLI[plcidf CLI]
    CLI --> LOCAL[内置 open-linux\nMatIEC → C → gcc/clang]
    LOCAL --> RUN[本地扫描运行时]
    CLI --> ADAPTER[项目自己的目标适配器]
    ADAPTER --> DEVICE[目标 PLC\n编译 / 下装 / 监控]
    RUN --> FEEDBACK[实际输出与验证结果]
    DEVICE --> FEEDBACK
    FEEDBACK --> WATCH[只读监视 · 梯形图 / ST / 时序图]
    FEEDBACK --> DEV
```

公共 SDK 提供命令入口、工程契约、本地 ST 工具链和适配器接口。具体设备的编译器、下载协议、业务策略、原始模型和运行数据放在独立应用目录，通过 SDK 路径或安装版本引用本框架。

当前内置后端已经支持真实 MatIEC 编译、本地部署、扫描执行、监控和场景断言。设备下装由应用适配器实现，并按目标分别验收；本地 Linux 可执行文件不等同于 PLC 固件。详见[架构与接口](docs/architecture.md)。

## ✨ 核心特性

| 能力 | 当前实现 |
| --- | --- |
| 统一命令 | `init`、`check`、`build`、`clean`、`flash`、`run`、`stop`、`monitor`、`watch`、`edit`、`doctor`、`verify`、`targets`、`toolchain`、`model`、`ladder` |
| 独立应用 | 一个项目一个根目录，使用 `plcidf.json` 声明源码、任务和目标 |
| 本地 ST 执行 | 固定版本 MatIEC 编译器，Linux / macOS 原生扫描运行时 |
| 需求验收 | `verify` 编译并执行逐扫描输入与预期输出场景 |
| 目标扩展 | schema3 项目适配器提供设备自己的构建、下装和监控实现 |
| 双向编辑 | ST、梯形图与 PLCopen XML 联动，可改指令引脚、函数体、分支、循环和跳转，按原场景逐扫描对比接口值 |
| 只读监视 | 实时接口、数组与结构体成员、嵌套功能块实例、未知值筛选、逐帧回放和时序图 |
| 执行轨迹 | 本地编译可开启 `--trace`，按执行顺序查看支持的赋值与调用返回值 |
| PLCopen 交换 | 按 TC6 2.01 交换有序 LD，支持数组、结构体、嵌套循环、跨网络跳转、标量读写引脚、递归函数图及已声明的外部库指令 |
| 结构化梯形图 | 用 PLC-IDF JSON 保存网络、嵌套控制结构、声明和注释，重新导入生成 ST |
| 模型读取 | 无需 MATLAB，静态检查 SLX 结构并提取其中的函数文本 |

控制应用的核心流程保持为 **读取数据 → 按指定控制策略处理 → 写回结果**。USB 监控是旁路功能，正常控制与通信恢复由 PLC 应用自主完成。SDK 不替应用添加控制策略。协作与交付规则见 [AGENTS.md](AGENTS.md)。

## 🚀 快速上手

### 安装 SDK

需要 Python 3.12 或更新版本。Linux／WSL 与 macOS 使用同一套命令。

```bash
git clone --branch main https://github.com/BUG423/other-plc-idf.git
cd other-plc-idf
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
export PLC_IDF_PATH="$PWD"
plcidf toolchain --install --json
```

`PLC_IDF_PATH` 指向 SDK checkout。应用放在独立的 `projects/<项目名>/` 下，该目录整体被 Git 忽略；也可使用仓库外路径。安装后的 `plcidf` 可直接操作这些项目，无需复制 SDK 源码。

`toolchain --install` 只写入两个私有位置：`~/.cache/plcidf/matiec`（工具链缓存，可用 `PLCIDF_OPEN_LINUX_TOOLCHAIN` 覆盖）和工程内的 `.plcidf/runtime`（构建、部署与运行记录）。它先检查宿主的构建工具，缺少时自行补足，从不安装到系统路径、不修改系统包：

* Linux／WSL：缺少 Autoconf／Automake 时，`--local-autotools` 从 Ubuntu 包中解出到缓存目录；不加该参数则从固定校验和的 GNU 源码包构建。
* macOS：无需虚拟机、无需 Homebrew。Xcode Command Line Tools 提供 clang、make、flex 和 Perl；系统自带的 `bison 2.3` 无法解析 MatIEC 的语法文件，因此一旦检测到 autotools 缺失或 bison 版本不足，就从固定校验和的 GNU 压缩包在缓存目录内构建 m4、Autoconf、Automake 和 Bison。

首次运行需要编译上游源码，耗时数分钟；之后复用已校验的工具链。`plcidf doctor --json` 会报告主机平台、工具链来源和每个操作是否可用。

### 双向编辑 ST 和梯形图

```bash
# 新建项目只需执行一次
plcidf init projects/logic_lab --template motor
plcidf -C projects/logic_lab edit --verify --trace
```

打开终端网址，点击触点切换常开常闭，或拖入其他变量。直接修改 ST 时，右侧梯形图自动更新。也可以切换到 [XML](docs/usage/PLCOPEN_FLOW.md)，修改连接和参数，自动重建 ST 与图形。点击“验证草稿”可在临时工程内按原需求复验。保存只写工程 ST，不向 PLC 下装。

在主程序里点 **＋ 指令**，可选择已声明的函数、功能块实例或外部过程，按类型连接引脚。双向引脚用 **↔** 标明，显示绑定变量的扫描末值。项目可在根目录提供[外部指令声明](docs/usage/VENDOR.md)。声明用于核对参数和连线，执行仍需对应的库。

带标签跳转、符合条件的尾递归和[单参数整数递推](docs/usage/PLCOPEN_INOUT.md)可通过 **转换为 MatIEC ST** 生成同一扫描内的循环。对于每层多次递归调用等不支持的形态，可以修改调用图，无法自动生成本地循环。

![电机控制的 ST 和梯形图双向编辑](docs/assets/motor-edit.png)

试试[装箱示例](docs/usage/EDIT.md#观察一次扫描内的三次累加)。点第 45 行可查看同一扫描内总重从 120 g 到 350 g、再到 700 g 的三次写入。在图上把 `FOR` 的终止值改为 2，ST 自动更新。点击“对比已保存版”定位第一处输出差异。

```bash
plcidf init projects/structured_lab --template structured
plcidf -C projects/structured_lab edit --verify --trace
```

用[读写参数示例](examples/open_linux/bindings/README.md)查看实时计数和心跳。点击 **设为基准**，再点 **只看变化**，即可看到每个变化接口的前后值。点击 `HEARTBEAT` 可定位到功能块的双向引脚。编辑时保留原版本采样，保存后可显式切换到新本机实例。已有实例使用 `edit --run-id "$RUN_ID"`。详见[编辑与实时运行](docs/usage/EDIT.md)。

```bash
plcidf init projects/bindings_lab --template bindings
plcidf -C projects/bindings_lab edit --live --trace --duration 600 --sample-ms 100
```

### 用梯形图查看 ST 运行状态

```bash
plcidf -C examples/open_linux/motor watch --verify
```

打开终端打印的本机地址，点击 `MOTOR`。在第 3 帧，定时器只走了 40 ms，页面会指出 `STARTUP_DELAY.Q` 仍为 0。前进一帧，定时器到达 60 ms，电机输出变为 1。点击网络行号可跳到带数值的 ST，切换到时序图可对照每一帧。

`--verify` 编译并回放本地场景。已有运行实例用 `watch --run-id "$RUN_ID"` 实时观测，已有验收报告用 `watch --replay`。通路按扫描末值推导，缺失、过期和断线数据明确标为未知。设备项目由可信适配器提供只读样本。详见[实时监视与回放](docs/usage/WATCH.md)。

### 在 macOS 上原生验证 ST

macOS 上整条链路是原生进程，不需要虚拟机，也不需要 MATLAB、Simulink、TIA 或任何厂商运行时。SDK checkout 内还提供一条命令完成「补工具链 → 编译 → 执行场景」：

```bash
./tools/verify-macos examples/open_linux/motor
```

将路径换成自己的 `open-linux` 工程即可；`PLCIDF_OPEN_LINUX_TOOLCHAIN` 可指定已有的工具链目录，此时只校验不重建。手工分步执行时用的仍是下一节的同一组命令，平台之间没有额外开关。

`verify` 在 macOS 上同样编译并执行真实 ST：MatIEC 生成 C，Apple clang 编成 Mach-O 可执行文件，实时运行时按本机时钟比例把扫描间隔换算为硬件时钟刻度，用 `mach_wait_until` 等待截止时间。实际调度仍取决于宿主负载，错过周期时不补造扫描。构建、部署和运行记录会写明主机操作系统、架构、实际编译器和可执行格式，因此 Linux 上构建的产物不会在 macOS 上被误用，反之亦然。

macOS 与 Linux 的差异只体现在宿主机机制上，不影响命令语义：进程身份用 `libproc`／`sysctl(KERN_PROCARGS2)` 读取而不是 `/proc`；停止改用「重新校验身份后 `kill(2)`」而不是 pidfd；执行前把带哈希的可执行文件复制到 0700 目录再执行，因为 macOS 不允许对 `/dev/fd/N` 取执行权限；新复制的 Mach-O 首次执行要先经系统校验（实测 140–160 ms，并发时可达 2.6 s），因此运行时先做一次不带扫描的启动探测，把这段延迟移出采样窗口。

### 创建、修改并验证 ST

```bash
plcidf init /tmp/motor_demo --template motor --json
plcidf -C /tmp/motor_demo check --json
plcidf -C /tmp/motor_demo verify --json
```

修改 `/tmp/motor_demo/main.st` 后再次运行 `verify`。`scenarios.json` 描述需求场景，报告默认写入该工程的 `.plcidf/verification.json`。不要通过修改预期输出掩盖实现错误。

`plcidf -C /tmp/motor_demo clean` 默认只列出会清理的本地构建快照，加 `--execute` 才删除；它不会动已部署的 release 和运行记录，也不会清理设备目标。

`verify` 实际编译并运行本地 ST，用于验证逻辑；物理 I/O、设备启动和硬实时性能需要独立验收。[完整命令流程](docs/architecture.md#本地项目的构建与运行)说明了单独构建、部署、监控和停止的用法。

### 使用自己的设备项目

```bash
plcidf -C /path/to/application check --json
plcidf -C /path/to/application build --json
plcidf -C /path/to/application build --execute --json
plcidf -C /path/to/application flash --execute --json
plcidf -C /path/to/application monitor --options /path/to/monitor.json --execute --json
```

应用须先提供 `plcidf.json` 和实际可用的目标适配器。schema3 操作默认预览；`--execute` 才加载并执行项目代码。以上是接口用法，具体设备能力取决于适配器实现，见[目标适配器契约](docs/architecture.md#目标适配器契约)。

### 导出梯形图与读取模型

```bash
plcidf ladder export examples/open_linux/boolean_ladder/main.st \
  --output-dir /tmp/boolean_ladder --json

plcidf ladder export examples/open_linux/structured/main.st \
  --plcopen --output-dir /tmp/structured_ld --json
plcidf ladder import /tmp/structured_ld/program.ld.xml --output /tmp/restored.st --json

plcidf model inspect /path/to/model.slx --json
```

默认导出组合布尔逻辑。`--extended` 支持异或、顺序线圈、自锁与部分条件赋值。`--typed` 生成带数值运算、标准块和任务的 PLCopen XML。`--plcopen` 通过标准 XML 节点和连线保留数组、循环与提前退出。若还要保留原始注释和排版，使用 `--structured` 生成 [PLC-IDF 结构化梯形图](docs/usage/STRUCTURED_LD.md)。厂商软件导入和设备编译须单独验证，详见 [ST → 梯形图](docs/usage/ST_TO_LADDER.md)。SLX 读取只分析文件结构和源码，不执行仿真。

## 🧪 测试

```bash
python -m pip install -r requirements-ci.txt
python -m pytest src/plc_idf/tests
python -m pytest tools/tests

# 真实 MatIEC 编译验收：先装好工具链，再跑同一批测试和检查脚本。
plcidf toolchain --install --json
python -m pytest src/plc_idf/tests
python tools/check_open_linux.py --toolchain-dir "$HOME/.cache/plcidf/matiec"
python tools/check_ai_workflow.py --toolchain-dir "$HOME/.cache/plcidf/matiec"
python tools/check_distribution.py --toolchain-dir "$HOME/.cache/plcidf/matiec"
```

依赖真实编译器的测试默认使用 `plcidf toolchain --install` 写入的 `~/.cache/plcidf/matiec`，`PLCIDF_OPEN_LINUX_TOOLCHAIN` 可指向别的已校验工具链；两处都找不到工具链时这些用例跳过，静态契约测试照常运行。CI 分别检查公共软件契约、真实本地编译运行，以及 sdist / wheel 在全新环境中的安装使用；不连接现场设备。CI 运行在 ubuntu 与 macos-15 上：WSL2 复用同一套 Linux 命令路径，没有单独的 CI 任务；Windows 原生运行和真机验收不在当前验证范围内。

## 📚 目录与文档

```text
src/plc_idf/       公共 CLI、项目契约与本地后端
examples/         通用 ST 与梯形图示例
tools/            编译器引导、工作流与发行包检查
docs/             架构、使用说明和能力边界
```

| 文档 | 内容 |
| --- | --- |
| [文档入口](docs/README.md) | 阅读顺序与接口导航 |
| [架构与项目规范](docs/architecture.md) | SDK / 应用分离、schema3、适配器和完整命令流程 |
| [双向编辑](docs/usage/EDIT.md) | 改图、改 ST、导入、草稿验收与实时切换 |
| [PLCopen 双向转换](docs/usage/PLCOPEN_FLOW.md) | 修改 XML、还原控制结构与校验结果 |
| [读写参数和递归](docs/usage/PLCOPEN_INOUT.md) · [跨网络跳转](docs/usage/JUMPS.md) | 编辑实参和跳转目标，转换尾调用和单参数整数递推 |
| [指令与函数编辑](docs/usage/INSTRUCTIONS.md) | 嵌套调用、引脚和函数体 |
| [结构化梯形图](docs/usage/STRUCTURED_LD.md) | 交换嵌套控制结构、网络与原始声明 |
| [按实例查看和编辑](docs/usage/EDIT_UNITS.md) | 区分实例状态与共享的功能块定义 |
| [复合变量及执行轨迹](docs/usage/TRACE.md) | 数组、结构体、嵌套实例和执行顺序 |
| [梯形图 → ST](docs/usage/LD_IMPORT.md) | PLCopen 导入与离线地址转换 |
| [实时监视与回放](docs/usage/WATCH.md) | 变量、功能块、通路、离线演示与设备接入 |
| [ST → 梯形图](docs/usage/ST_TO_LADDER.md) | 支持语法、输出文件和验证范围 |
| [协作规范](AGENTS.md) | 读算写铁律、交付节奏、目录和记录要求 |

仓库只维护 `main` 分支。`plcidf` 是主命令，`py2plc` 保留为等价别名。

---

## 📄 知识产权与许可

本项目采用 **[PolyForm Noncommercial 1.0.0](LICENSE)** 非商业许可；商业使用需取得相应授权。编译器和其他第三方组件保留各自许可。设备工程、现场模型、厂商二进制及运行数据由独立应用管理，不随公共 SDK 发布。
