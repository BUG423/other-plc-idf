# ⚡ PLC-IDF

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS%20%7C%20WSL2-orange?logo=linux&logoColor=white)](https://www.kernel.org/)
[![ST](https://img.shields.io/badge/Language-Structured%20Text-blue)](docs/architecture.md)
[![CI](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml/badge.svg?branch=main)](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml)
[![License](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-red)](LICENSE)

PLC-IDF 参考 ESP-IDF 的开发流程，用 ST 编写控制程序，用一套命令构建、部署和监控，在同一窗口查看梯形图和实时数值。

---

## 🔌 Easy521 储能演示

**[下载 Windows x64 离线包](https://github.com/BUG423/other-plc-idf/raw/main/projects/ez521-bess/EZ521-Windows.zip)** · [现场工程与控制策略](projects/ez521-bess/README.md) · [AI 交接](projects/ez521-bess/AI_HANDOVER.md)

完整解压，接好 Type-C，双击 `START.cmd` 打开只读看板。Windows 串口需现场验证。PLC 自主运行，接通仿真机后可能主动写入 P/Q。演示无需重新下装。

## 🧭 从代码到运行状态

![PLC-IDF 电机场景第 4 扫，左侧对照接口变化，中间显示 ST，右侧显示定时器与梯形图通路](docs/assets/dev-monitor.png)

上图是本机电机场景的第 4 次扫描。定时器从 40 ms 走到 60 ms，`MOTOR` 从 0 变为 1。点击变量就能定位到 ST 第 26 行和梯形图网络 06。查看“执行轨迹”可以区分本次实际执行的语句和扫描结束时的变量值。

## ✨ 核心特性

| 开发任务 | PLC-IDF 提供的能力 |
| --- | --- |
| 编写控制逻辑 | ST、梯形图、[FBD 功能块图和 PLCopen XML](docs/usage/PLCOPEN_FLOW.md) 共用草稿。可编辑[厂商指令和变长参数](docs/usage/VENDOR.md)，识别有明确执行顺序的多实例反馈环 |
| 快速运行 | `dev` 在 Linux 或 macOS 用 MatIEC 编译、部署到本机内存并打开编辑服务，默认记录执行轨迹 |
| 查看接口 | 按类型筛选 I/O、标出未知值、对照基准帧和语句轨迹。[Easy521 调试窗口](projects/ez521-bess/demo/DEBUG.md)支持设备信息读回与本地点位匹配，实验 v4 可直接从 PLC 读取 ST 符号目录和编译期映射 |
| 验证改动 | `verify` 按场景逐扫描检查输入和输出，编辑器可对比两份程序并定位首处差异 |
| 接入设备 | `deploy` 将同一次构建的完整应用交给目标适配器，逐步核对下装、启动及监控身份 |

## 🚀 快速上手

### 1. 安装一次

需要 Python 3.12 或更新版本。Linux、WSL 中的 Linux 环境和 macOS 使用相同命令。

```bash
git clone --branch main https://github.com/BUG423/other-plc-idf.git
cd other-plc-idf
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
export PLC_IDF_PATH="$PWD"
plcidf toolchain --install
```

首次安装需要构建工具链，默认缓存在 `~/.cache/plcidf/matiec`。已有工具链可用 `PLCIDF_OPEN_LINUX_TOOLCHAIN` 指定目录。仅离线编辑时可以跳过最后一行。macOS 也可运行 `./tools/verify-macos examples/open_linux/motor` 完成本机验收。

### 2. 创建工程，打开开发窗口

```bash
plcidf init projects/first_plc --template bindings
plcidf -C projects/first_plc dev
```

打开终端打印的本机网址。默认每 20 ms 执行一次计数程序，`HEARTBEAT` 每 10 扫翻转一次。

1. 点 **设为基准**，再点 **只看变化**。点 **I/O** 可只看工程输入和输出。
2. 点 `COUNTER` 定位到调用处，把 `Advance(1, COUNTER)` 改成 `Advance(2, COUNTER)`。梯形图和 XML 自动更新。草稿未运行时，左栏继续标明原运行版，图中不会沿用旧值。
3. 点 **保存 ST**，再点 **运行已保存版本**。本机实例从初始状态启动。用 `Ctrl+C` 关闭开发服务和它启动的本机实例。

`dev` 的本机运行默认限时 600 秒，可用 `--duration` 调整至 1–3600 秒。`--sample-ms` 指定采样间隔，采样可能漏掉短脉冲。`dev --offline` 可以只编辑。

### 3. 复现一次电机启动

```bash
plcidf init projects/logic_lab --template motor
plcidf -C projects/logic_lab dev --verify
```

选择 `start_delay_boundary`，在第 3 帧设基准，前进一帧即可复现首页效果。把定时器的 `PT` 从 `T#60ms` 改成 `T#100ms`，点 **对比已保存版**，观察第 4 帧的输出差异。演示后撤销即可。

可选模板还有 `counter`（默认计数器）和 [`structured`](examples/open_linux/structured/README.md)（数组、分支与嵌套循环）。更多操作见[编辑指南](docs/usage/EDIT.md)。

## 🔌 部署与目标接入

```bash
plcidf -C projects/logic_lab targets --json
plcidf -C projects/logic_lab deploy --watch
plcidf -C projects/logic_lab deploy --execute --watch
```

以上示例使用 `open-linux`。第二条命令只预览，第三条自动构建、安装本地应用、启动并连接只读梯形图，无需手传清单路径或运行编号。关闭这个只读窗口不会停止程序。单独的 `build`、`flash`、`run`、`monitor`、`stop` 命令仍可用于脚本和分步排查。

**接入一款新的 PLC** 可以先建立独立工程，使用同一份 ST 做本机模拟。

```bash
plcidf init projects/line_a --target line-a
plcidf -C projects/line_a dev --verify
```

`line-a` 是自定义目标标识。新模板含五帧验收场景和一个未接入设备的适配器。`dev --verify` 在临时目录用 MatIEC 回放兼容的 ST，页面标明目标未连接。设备工程直接运行 `dev` 默认离线编辑。

真实下载需要该型号可用的编译、打包和下载接口。可以封装独立工具、厂商命令行或自动化接口。仅有寄存器读写能力时，先接入只读监视。SDK 不提供通用厂商固件或通用下载协议。详见[创建目标](docs/usage/ADAPTER_INIT.md)和[部署契约](docs/usage/ADAPTER_WORKFLOW.md)。

## 🧪 测试

```bash
python -m pip install -r requirements-ci.txt
python -m pytest src/plc_idf/tests tools/tests
plcidf -C examples/open_linux/motor verify --trace --json
python tools/check_distribution.py --toolchain-dir "$HOME/.cache/plcidf/matiec"
```

缺少真实工具链时，依赖 MatIEC 的测试会跳过。CI 检查公共 SDK 和宿主机运行流程。厂商工具、WSL 调用 Windows 软件、硬件 I/O 和实时性各自独立验收。

## 📚 项目结构与文档

| 位置 | 内容 |
| --- | --- |
| [src/plc_idf](src/plc_idf) | CLI、项目契约、[工作流](src/plc_idf/workflow)、后端及监控窗口 |
| [examples/open_linux](examples/open_linux) | 不含设备数据的通用示例 |
| `projects/<项目名>/` | 一个应用一个根目录，除 ez521-bess 外默认由 Git 忽略，也支持仓库外的独立工程 |
| [tools](tools) · [测试](src/plc_idf/tests) | 工具链引导、打包检查、浏览器与编译回归 |
| [文档目录](docs/README.md) | [架构](docs/architecture.md) · [实时监视](docs/usage/WATCH.md) · [执行轨迹](docs/usage/TRACE.md) · [读写参数和递归](docs/usage/PLCOPEN_INOUT.md) · [跨网络跳转](docs/usage/JUMPS.md) |

仓库仅维护 `main` 分支。`plcidf` 是主命令，`py2plc` 为兼容别名。公共 SDK 和私有现场工程的边界见 [AGENTS.md](AGENTS.md)。

---

## 📄 知识产权与许可

本项目采用 **[PolyForm Noncommercial 1.0.0](LICENSE)** 非商业许可，商业使用需取得相应授权。编译器和其他第三方组件保留各自许可。设备工程、现场模型、厂商二进制及运行数据由独立应用管理，不随公共 SDK 发布。
