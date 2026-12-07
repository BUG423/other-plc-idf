# ⚡ PLC-IDF

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20WSL2-orange?logo=linux&logoColor=white)](https://www.kernel.org/)
[![ST](https://img.shields.io/badge/Language-Structured%20Text-blue)](docs/architecture.md)
[![CI](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml/badge.svg?branch=main)](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml)
[![License](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-red)](LICENSE)

参考 ESP-IDF 的 PLC 开发框架，在 Linux / WSL 中统一组织 ST 编写、项目检查、构建、下装和运行监控。

---

## 🧭 架构与工作流

```mermaid
flowchart LR
    DEV[开发者 / 终端 AI] --> APP[独立应用项目\nST + 项目清单 + 需求场景]
    APP --> CLI[plcidf CLI]
    CLI --> LOCAL[内置 open-linux\nMatIEC → C → GCC]
    LOCAL --> RUN[本地扫描运行时]
    CLI --> ADAPTER[项目自己的目标适配器]
    ADAPTER --> DEVICE[目标 PLC\n编译 / 下装 / 监控]
    RUN --> FEEDBACK[实际输出与验证结果]
    DEVICE --> FEEDBACK
    FEEDBACK --> DEV
```

公共 SDK 提供命令入口、工程契约、本地 ST 工具链和适配器接口。具体设备的编译器、下载协议、业务策略、原始模型和运行数据放在独立应用目录，通过 SDK 路径或安装版本引用本框架。

当前内置后端已经支持真实 MatIEC 编译、本地部署、扫描执行、监控和场景断言。设备下装由应用适配器实现，并按目标分别验收；本地 Linux 可执行文件不等同于 PLC 固件。详见[架构与接口](docs/architecture.md)。

## ✨ 核心特性

| 能力 | 当前实现 |
| --- | --- |
| 统一命令 | `init`、`check`、`build`、`flash`、`run`、`stop`、`monitor`、`doctor` |
| 独立应用 | 一个项目一个根目录，使用 `plcidf.json` 声明源码、任务和目标 |
| 本地 ST 执行 | 固定版本 MatIEC 编译器和 Linux 扫描运行时 |
| 需求验收 | `verify` 编译并执行逐扫描输入与预期输出场景 |
| 目标扩展 | schema3 项目适配器提供设备自己的构建、下装和监控实现 |
| 图形表达 | Boolean ST 子集导出梯形图 SVG、PLCopen XML 和结构 JSON |
| 模型读取 | 无需 MATLAB，静态检查 SLX 结构并提取其中的函数文本 |

控制应用的核心流程保持为 **读取数据 → 按指定控制策略处理 → 写回结果**。USB 监控是旁路功能，正常控制与通信恢复由 PLC 应用自主完成。SDK 不替应用添加控制策略。协作与交付规则见 [AGENTS.md](AGENTS.md)。

## 🚀 快速上手

### 安装 SDK

以下是 Linux／WSL 的安装方式，需要 Python 3.12 或更新版本。本地 ST 编译另需 GCC、Autoconf、Automake、Bison 和 Flex。

```bash
git clone --branch main https://github.com/BUG423/other-plc-idf.git
cd other-plc-idf
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
export PLC_IDF_PATH="$PWD"
```

Ubuntu / Debian 的编译依赖可通过以下命令安装：

```bash
sudo apt-get install build-essential autoconf automake bison flex
plcidf toolchain --install --local-autotools --json
```

`PLC_IDF_PATH` 指向 SDK checkout。应用放在独立的 `projects/<项目名>/` 下，该目录整体被 Git 忽略；也可使用仓库外路径。安装后的 `plcidf` 可直接操作这些项目，无需复制 SDK 源码。

### 在 Mac 上一条命令验证 ST

在 SDK checkout 根目录运行：

```bash
./tools/verify-macos examples/open_linux/motor
```

将路径换成自己的 `open-linux` 工程即可。命令使用 Lima 启动专用的 Ubuntu 虚拟机，首次运行下载缺少的工具，后续复用虚拟机磁盘和已校验的 MatIEC。Mac 重启或虚拟机关机后再次运行同一条命令即可。已有 Lima 可通过 `PATH` 使用，否则命令下载并校验固定版本。

命令将项目清单、ST 源码和 `scenarios.json` 交给本机虚拟机，直接运行 `plcidf verify`，在标准输出返回 JSON 并保留验证的退出状态。报告中的构建产物和扫描记录路径位于虚拟机内。可以用 `limactl stop plcidf-verify` 关闭虚拟机，工具链和报告仍保留在虚拟机磁盘上。如果命令为你安装了 Lima，使用它的完整路径：

```bash
"${LIMA_HOME:-$HOME/.lima}/_plcidf/lima-2.3.0/bin/limactl" stop plcidf-verify
```

### 创建、修改并验证 ST

```bash
plcidf init /tmp/motor_demo --template motor --json
plcidf -C /tmp/motor_demo check --json
plcidf -C /tmp/motor_demo verify --json
```

修改 `/tmp/motor_demo/main.st` 后再次运行 `verify`。`scenarios.json` 描述需求场景，报告默认写入该工程的 `.plcidf/verification.json`。不要通过修改预期输出掩盖实现错误。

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

plcidf model inspect /path/to/model.slx --json
```

梯形图目前支持 Boolean 赋值及 `AND/OR/NOT` 表达式，不支持的语句明确拒绝。导出的图形和 XML 尚不代表厂商软件导入或设备编译通过，详见 [ST → 梯形图](docs/usage/ST_TO_LADDER.md)。SLX 读取只分析文件结构和源码，不执行仿真。

## 🧪 测试

```bash
python -m pip install -r requirements-ci.txt
python -m pytest src/plc_idf/tests

# 使用已经安装的真实 MatIEC 编译器执行集成验收。
export PLCIDF_OPEN_LINUX_TOOLCHAIN="$HOME/.cache/plcidf/matiec"
python -m pytest src/plc_idf/tests
python tools/check_open_linux.py --toolchain-dir "$PLCIDF_OPEN_LINUX_TOOLCHAIN"
python tools/check_ai_workflow.py --toolchain-dir "$PLCIDF_OPEN_LINUX_TOOLCHAIN"
python tools/check_distribution.py --toolchain-dir "$PLCIDF_OPEN_LINUX_TOOLCHAIN"
```

未指定工具链时，依赖真实编译器的测试会跳过。CI 分别检查公共软件契约、真实本地编译运行，以及 sdist / wheel 在全新环境中的安装使用；不连接现场设备。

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
| [ST → 梯形图](docs/usage/ST_TO_LADDER.md) | 支持语法、输出文件和验证范围 |
| [协作规范](AGENTS.md) | 读算写铁律、交付节奏、目录和记录要求 |

仓库只维护 `main` 分支。`plcidf` 是主命令，`py2plc` 保留为等价别名。

---

## 📄 知识产权与许可

本项目采用 **[PolyForm Noncommercial 1.0.0](LICENSE)** 非商业许可；商业使用需取得相应授权。编译器和其他第三方组件保留各自许可。设备工程、现场模型、厂商二进制及运行数据由独立应用管理，不随公共 SDK 发布。
