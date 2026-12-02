# ⚡ PLC-IDF

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20WSL2-orange?style=flat-square&logo=linux&logoColor=white)](https://www.kernel.org/)
[![Language](https://img.shields.io/badge/Language-Structured%20Text-blue?style=flat-square)](docs/AI_PROGRAMMING.md)
[![Target PLC](https://img.shields.io/badge/Target-Inovance%20Easy521-9370DB?style=flat-square)](docs/EASY521_CLI.md)
[![CI](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml/badge.svg?branch=main)](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-red.svg)](LICENSE)

> **PLC-IDF** 是面向终端 AI 的 PLC 开发工具链，对标 ESP-IDF 的开发流程，将需求描述、ST 代码、编译部署与运行反馈串联起来，提供 Linux 本地运行后端与汇川 Easy521 兼容后端。

---

## 🖼️ 工作流与系统架构

```mermaid
flowchart LR
    AI["🤖 Linux / WSL AI 终端<br/>描述需求 · 修改 ST"] --> CLI["⚡ plcidf CLI"]
    CLI --> OPEN["🐧 Linux 本地后端<br/>MatIEC → C → GCC → ELF"]
    CLI --> VENDOR["🪟 Easy521 兼容后端<br/>已有 Windows AutoShop 工程"]
    AI --> DATA["🔌 Modbus TCP 工具<br/>D 区读写与读回"]
    AI --> USB["🔎 独立 USB 只读查询<br/>Linux 状态、时钟与应用文件已实测"]
    AI --> OBJECT["🧩 WSL 原生 BESS<br/>完整 ST → ARM → 绑定 → 18 文件"]
    VENDOR --> PLC["🎛️ Easy521<br/>应用下装已有实测"]
    USB --> PLC
    OBJECT -->|"USB 下装 · 17 文件独立核对"| PLC
    DATA -->|"合成测量 · 真实 PLC 策略结果"| PLC
    OPEN --> REPORT["📋 编译记录与逐扫描断言"]
    PLC -.->|"设备数据与人工观察"| FEEDBACK["📝 反馈与下一轮需求"]
    REPORT --> AI
    FEEDBACK --> AI

    style OPEN fill:#f0fdf4,stroke:#22c55e,color:#14532d
    style VENDOR fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    style PLC fill:#fff7ed,stroke:#f97316,color:#7c2d12
```

Linux 本地后端已能真实编译、执行与验收 ST。2026-12-01 的 Easy521 BESS profile 进一步完成 **WSL 原生完整应用构建、USB 下装、独立文件读回，以及真实 PLC 的以太网策略闭环**，见[真机验收报告](docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md)。此前 [2026-10-19 RUN 故障](docs/research/firmware/39-native-download-fault-2026-10-19.md)与本轮早期失败原貌保留。

本次电脑生成测量，PLC 执行控制器，39 个输入帧全部通过；30 步电脑模型的线路负载率从 1.1 降至 0.95000058。本轮验收结束时设备 RUN、邮箱禁用、P/Q 指令为 0。新应用使用 D100–D118 输入与 D200–D211 输出，旧 D0–D18 monitor 配置不适用。结果限定本设备与此模板 profile；真实仿真机、物理 I/O、永久身份和硬实时另验。源码、协议和数据统一从 [BESS 入口](projects/bess_supervisor/README.md)进入。

---

## ✨ 核心特性

| 能力 | 实现与范围 |
| :--- | :--- |
| 🤖 **AI 编程与需求验收** | AI 直接修改 ST 和场景文件；`verify` 执行真实编译与逐扫描 expected/actual 断言，支持电机逻辑和 REAL 滞回示例。 |
| 🔋 **BESS PLC 工程入口** | REAL32 控制器、帧序号/超时邮箱已在本台 Easy521 通过 39 帧策略验收；`plcidf bess` 支持 PC 合成测量预览/注入与输出采集。 |
| 🔎 **模型来源与时序核对** | `plcidf model inspect` 无需 MATLAB，只读提取 SLX 函数、结构和来源；`plcidf bess timing-check` 离线核对测量/扫描周期与计数。静态提取不替代模型运行或现场实时验收。 |
| 🐧 **Linux 原生运行** | 固定 MatIEC 工具链，提供工程创建、构建、部署、本地运行、监测与停止；物理 I/O 和工业实时性另行验收。 |
| 🎛️ **Easy521 工程兼容** | WSL 调用已安装 AutoShop，支持已有工程 MAIN 同步、真实编译、下载与证据记录；当前保留 Windows 依赖。 |
| 🧩 **原生应用构建** | BESS 新 profile 完成 MatIEC→ARM、既有分配/运行库 bundle 复用、18 文件下装与真机执行；其他机型、模板和任意 ST 工程仍分别验收。 |
| 🔌 **数据控制与监测** | 本次 17 个应用/配置文件独立核对相同；显式 STOP/RUN 与状态读回一致，真实以太网收到 PLC 发布序号及策略输出。 |
| 📝 **现场反馈** | 人工记录、仪器记录校验及多轮摘要；关联需求/程序/目标，核对日期与附件哈希，未知项保留。 |
| 📋 **可追溯记录** | 源码、构建产物、部署候选与验证结果分开记录；超时或无法核验时返回失败或 unknown，不自动重放设备写操作。 |

项目曾用名 **py2plc**，Python 包名为 `plc_idf`，命令名为 `plcidf`；`py2plc` 保留为等价命令别名。历史工程与探测档案按原貌保留。

---

## 🚀 快速上手与运行

### 1. 安装开发环境

Linux 或 WSL2 下使用 Python 3.12 及以上版本；本地 ST 编译还需要 C/C++ 编译器、Autoconf、Automake、Bison 和 Flex。

```bash
git clone --branch main https://github.com/BUG423/other-plc-idf.git
cd other-plc-idf
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-ci.txt -e .
```

Easy521 兼容后端另需 Windows、已安装 AutoShop 与对应设备驱动。USB 所有权切换及现场工程配置见 [Easy521 操作说明](docs/EASY521_CLI.md)。

### 2. 让 AI 编写并验证 ST

```bash
plcidf doctor --target open-linux --json
plcidf toolchain --install --local-autotools --json
plcidf new /tmp/ai_motor --target open-linux --template motor --json
plcidf verify /tmp/ai_motor --json
```

可直接向终端 AI 描述：“阅读 `/tmp/ai_motor`，将启动延时改为100ms，保留停止优先和故障联锁，补充说明设计意图及边界条件的注释，更新需求场景并执行 `plcidf verify`。”

验收结果默认保存在工程 `.plcidf/verification.json`。这里运行的是本机软件逻辑，无需额外实物；完整步骤见 [AI 编程说明](docs/AI_PROGRAMMING.md)。

### 3. 核对 BESS 控制器与数据

完成前文固定 MatIEC 安装后，在仓库根目录验证真实 ST 控制器和邮箱工程，再预览一帧 PC 合成测量：

```bash
plcidf verify examples/open_linux/bess_supervisor --json
plcidf verify examples/open_linux/bess_supervisor/mailbox --json
plcidf bess exercise \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --values 1 -1.2 .2 1.1 .6 0 0 --sequence 1 --enable
```

`verify` 实际编译执行本地 ST，预览不连接设备。本台 Easy521 已完成独立的[真实 USB/以太网验收](docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md)；算法镜像检查和源码见 [BESS 项目入口](projects/bess_supervisor/README.md)。新运行数据统一归 `.plcidf/bess_supervisor/<UTC-run-id>/`，历史证据保留原址，详见 [数据规范](projects/bess_supervisor/DATA_LAYOUT.md)。

正式设备的工程单位、基准和方向可用 [`plcidf bess prepare`](projects/bess_supervisor/COMMISSIONING.md) 离线换算并保存输入帧预览。已有应用的 P/Q、模式与序号可通过 [`plcidf bess observe`](projects/bess_supervisor/MAILBOX_PROTOCOL.md#只读观测) 只读采集，无需注入测量。先预览读取计划：

```bash
plcidf bess observe \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --samples 3 --interval 0.02 --preview
```

新增 SLX 可直接做离线来源检查，无需安装 MATLAB：

```bash
plcidf model inspect data/ieee33_bess_adaptiveys_R2022b.slx --json
plcidf bess timing-check \
  --task-ms 5 --measurement-ms 20 \
  --window-scans 10 --dwell-scans 10 --recover-scans 10 --timeout-scans 20
```

这里的周期仅演示既有配置。源码导出、审查结果与 PLC 设计见 [SLX 使用说明](docs/usage/SLX_INSPECTION.md)和[本轮交付报告](docs/management/SLX_PLC_DELIVERY_2026-12-02.md)；上述命令不运行电路或访问设备。

### 4. 独立查询 Easy521 USB 原始数据

```bash
python tools/read_easy521_usb_runtime.py --profile gcm-state
python tools/read_easy521_usb_runtime.py --profile gcm-state --execute --busid 7-2

# 固定 M8013 时钟读取：默认预览，显式执行才访问设备。
python tools/read_easy521_usb_memory.py --profile m8013
python tools/read_easy521_usb_memory.py --profile m8013 --execute --busid 7-2
```

执行前关闭 AutoShop，并用 `usbipd list` 核对本次设备位置；`7-2` 是本次供电台架的位置，不能直接沿用到其他连接。工具在设备锁内重新枚举，只发送一次固定读取请求，保留原始响应和解释边界。当前通过 WSL 调用 Windows libusb0 驱动。`gcm-state` 沿厂商 CPU 状态链读取；默认 `literal` 属于另一条原始索引查询。用法和当前布局限制见[Easy521 操作说明](docs/EASY521_CLI.md)。

原生 Linux 后端可先离线预览：

```bash
python tools/read_easy521_usb_runtime.py --transport linux-native --profile gcm-state
```

原生实际命令省略 `--linux-device` 即使用[自动 USB 准备](docs/usage/USB_AUTOMATION.md)：先校验本地参数，再按需附加、核对用户权限，并在实际会话中释放/恢复 CDC 驱动。首次 Windows 策略安装会自动触发正常 UAC；日常无需手动输入 PowerShell 命令，默认预览仍零设备访问。本轮真实只读查询和驱动恢复见[2026-12-02 验收](docs/management/USB_AUTOMATION_2026-12-02.md)。显式 `BUS:ADDRESS` 保留低层方式，不隐式准备主机。早期控制接口0/数据接口1记录见[25号](docs/research/firmware/25-native-linux-device-reads-2026-10-19.md)，[24号](docs/research/firmware/24-linux-native-usb-2026-10-19.md)保留初稿与前置实验。

应用文件读取同样默认零设备访问预览，凭据必须显式提供；下面的全零编码只在本台设备的读取实验中被接受：

```bash
python tools/easy521_application_usb.py \
  --remote-name userprog.foid --credential-hex 0000000000000000
```

实际执行、私有输出、超时和大文件 USB 边界见[应用协议](docs/research/firmware/26-native-application-protocol-2026-10-19.md)。带完整注释的原生构建样例见 [easy521_native_memory](examples/easy521_native_memory)，仅适用于已固定的既有变量与任务接口。

新增 `run`、`stop` 与 `download --manifest` 原生命令，默认预览。MatIEC 条件示例到本机配置候选的完整命令、主机语义验证及真机待验项见[Linux 原生集成](docs/research/firmware/36-native-linux-integration-2026-10-19.md)。

`run/stop --wait-state` 可显式增加有界独立状态查询，写指令只发一次；未加此参数时仅报告 ACK。见[状态等待](docs/research/firmware/42-explicit-state-wait-2026-10-19.md)。[外部变量对齐修正](docs/research/firmware/40-unaligned-external-memory-2026-10-19.md)与[三 BOOL I/O 编译探针](docs/research/firmware/37-matiec-io-probe-2026-10-19.md)仍是待真机验收的候选，不能用于声称故障已修复。

### 5. 读取或预览 Modbus 数据操作

确认真实 PLC IP 和寄存器用途后，在仓库内运行：

```bash
# PLC_IP 由实际设备地址替换；D100 仅示范地址语法。
python tools/easy521_d_control.py read --host "$PLC_IP" --d 100 --count 2

# 默认只生成写入计划，不建立连接。
python tools/easy521_d_control.py write --host "$PLC_IP" --d 100 --value 123
```

显式添加 `--execute` 才进行一次写入及读回。数据写入的业务含义由 PLC 程序决定；读回相同不证明 CPU 已扫描、输出端子动作或数值掉电保持。用法、地址绑定与实际连接证据见 [直接控制研究](docs/management/EASY521_DIRECT_CONTROL_2026-10-18.md)。

---

## 🛠️ 构建与测试

```bash
# CLI 和只读监测回归；排除真实 Windows USB 枚举。
python -m pytest src/plc_idf/tests wsl-tools/tests -q -k 'not test_devices_real_readonly'

# 离线文件契约、协议、编译工作进程和本机回环报文测试。
python -m pytest tools/tests -q
```

[GitHub Actions](https://github.com/BUG423/other-plc-idf/actions/workflows/software-tests.yml) 验证软件回归、真实 Linux ST 编译、AI 场景与独立安装。真机下载、CPU 运行、物理 I/O 和修改规则后的设备行为分别留存实测证据，软件测试不替代硬件验收。

---

## 🗂️ 工程与文档导航

根目录保留包配置、许可、协作规范与现用 Python 参考入口；模型、教程和历史报告按用途归位：

```text
src/plc_idf/                      CLI 与后端
tools/                           独立工具
examples/                        可运行示例
plc/                             ST 源码与厂商工程
projects/bess_supervisor/         BESS 配置、索引与 models/ 原模型
data/                            新提供的原始模型与来源说明
docs/usage/                      使用说明与 AutoShop 入门教程
docs/reports/                    项目汇报与 legacy/ 旧报告
docs/management/                 任务、验收与目录迁移记录
```

| 入口 | 内容 |
| :--- | :--- |
| [2026-12-02 重装前交付与 AI 接手](docs/management/REINSTALL_HANDOFF_2026-12-02.md) | 今日完整成果、最后设备快照、反馈缺口、软件核验和 Git 之外必须保留的证据 |
| [项目阶段建设报告](docs/reports/PLC_IDF_PROJECT_REPORT_2026-12-01.md) / [我来在线报告](https://www.wolai.com/cgeUxDcySHoEkucAdqeBgY) | 面向项目汇报的定位、方案、阶段成果、当前问题与后续安排 |
| [BESS 统一入口](projects/bess_supervisor/README.md) / [本轮需求](docs/requirements/BESS_PLC_REFACTOR_2026-12-01.md) / [任务分工](docs/management/BESS_PLC_TASKS_2026-12-01.md) | Python → PLC、WSL 原生构建烧录、PC 合成测量与网口反馈验收、资产和数据索引 |
| [SLX 本轮交付](docs/management/SLX_PLC_DELIVERY_2026-12-02.md) / [策略来源](docs/reports/SLX_CONTROL_AUDIT_2026-12-02.md) / [PLC 设计与时序](docs/architecture/BESS_PLC_DESIGN_2026-12-02.md) | 新旧模型、Python 与 ST 对照；控制职责、算法问题及实时边界 |
| [控制策略技术框图与路线](docs/architecture/BESS_CONTROL_TECHNICAL_OVERVIEW_2026-12-02.md) / [四页图件 PDF](docs/architecture/assets/bess-control-2026-12-02/bess-control-technical-diagrams.pdf) | 模型全景、7 路业务输入/2 路功率指令、策略流程、PLC 部署路线；PNG / SVG 可单独使用 |
| [原模型与逻辑图](projects/bess_supervisor/models/README.md) / [AutoShop 入门教程](docs/usage/AutoShop_Easy521入门教程.md) / [旧报告](docs/reports/legacy/README.md) | 原始资料保留文件名与内容；旧教程和报告按原观察日期解读 |
| [目录整理记录](docs/management/REPOSITORY_LAYOUT_2026-12-02.md) | 四份根目录资料的新旧位置、SHA-256 与历史链接说明 |
| [AI 编程](docs/AI_PROGRAMMING.md) / [人工反馈](docs/FEEDBACK_CAPTURE.md) | 需求、ST、场景、人工/仪器记录与多轮汇总的实际用法 |
| [Easy521 闭环需求](docs/requirements/EASY521_AI_LOOP_2026-10-19.md) / [任务分工](docs/management/EASY521_AI_TASKS_2026-10-19.md) | Linux 原生目标、人工观察记录、代码注释标准和本轮分派 |
| [Easy521 操作说明](docs/EASY521_CLI.md) | 真实构建/下装记录、命令、当前限制与诊断 |
| [Y0 真机实验](docs/research/firmware/20-powered-led-bench-2026-10-19.md) / [灯程序](examples/easy521_led_blink) | 接入 24 V 后的源码、编译、下载、独立读回和人工观察 |
| [A9/B9 接线](docs/usage/EASY521_LOAD_WIRING.md) / [Linux 最新验证](docs/research/firmware/21-linux-existing-global-bindings-2026-10-19.md) | TN/TP 负载回路、真实本地闭环与 Easy521 原生构建进展 |
| [FOID 配置](docs/research/firmware/22-linux-foid-packaging-2026-10-19.md) / [原生 ST 探针](docs/research/firmware/23-linux-st-abi-2026-10-19.md) / [原生 USB](docs/research/firmware/24-linux-native-usb-2026-10-19.md) | 并行推进的严格离线检查、受限源码编译和只读通信后端，完整原生应用仍未通过 |
| [Linux USB 真机读取](docs/research/firmware/25-native-linux-device-reads-2026-10-19.md) | 控制/数据接口纠正、8次状态/时钟读取、审计守卫与host恢复，应用下载另验 |
| [原生应用协议](docs/research/firmware/26-native-application-protocol-2026-10-19.md) / [编译绑定](docs/research/firmware/27-native-bound-application-2026-10-19.md) / [配置候选](docs/research/firmware/28-fixed-application-config-2026-10-19.md) | 单次原生文件事务、新 ST 实际编译及固定接口 18 文件组合；设备运行另验 |
| [原生应用真机读回](docs/research/firmware/32-native-application-readback-2026-10-19.md) | 17 个执行/配置文件、设备哈希、USB 边界修复、历史失败和主机恢复 |
| [Linux 原生集成](docs/research/firmware/36-native-linux-integration-2026-10-19.md) / [原生命令](docs/research/firmware/35-cli-native-application-2026-10-19.md) | 真实 MatIEC 条件程序、新对象与现机配置组合、run/stop/download 预览及验收边界 |
| [直接控制研究](docs/management/EASY521_DIRECT_CONTROL_2026-10-18.md) | 数据协议、CPU 模式、应用下载和底层系统的证据边界 |
| [实施计划](docs/management/PLAN.md) / [进展](docs/management/PROGRESS.md) | 任务、验收条件、分工与 GitHub 跟踪 |
| [协议与固件研究](docs/research/README.md) | 手册核验、通信实现、链接/包装及芯片资料研究 |
| [文档总导航](docs/README.md) | 需求、架构、设计决定、历史档案与审计 |
| [src/plc_idf](src/plc_idf) / [tools](tools) | CLI、目标后端与独立研究工具 |
| [examples](examples) / [plc](plc) | Linux 示例、Easy521 探针与原生工程资产 |

仓库只维护 **`main`** 分支。协作与代码注释规范见 [AGENTS.md](AGENTS.md)；原始探测、设备证据和历史报告保留其观察日期。

---

## 📄 知识产权与开源协议

本项目遵循 **[PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0)** 非商业许可，完整条款见 [LICENSE](LICENSE)：

- ❌ **商业用途需另行授权**：使用本项目须遵守许可证规定的用途与分发条件。
- 📦 **第三方组件保留原许可**：pymodbus、pyserial、编译器及厂商资产分别遵循各自条款。
- 🏷️ **历史名称保留**：旧档案中的 py2plc 指本项目，不改写历史证据。
