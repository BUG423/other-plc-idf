# 🔋 BESS PLC 工程入口

2026-12-03 联合P/Q新策略候选见[本轮交付与边界](../../docs/management/BESS_JOINT_CONTROL_DELIVERY_2026-12-03.md)、[调研选型](../../docs/research/BESS_JOINT_CONTROL_ALGORITHMS_2026-12-03.md)、[统一目标与框图](../../docs/architecture/BESS_JOINT_PQ_DESIGN_2026-12-03.md)和[完整离线对照](../../docs/reports/BESS_JOINT_CONTROL_BENCHMARK_2026-12-03.md)。Python/ST优化及独立保护已验证，参数各有取舍；该候选尚未接入现场，不替代下文原策略的实际部署记录。

SLX、原 Python 与当前 PLC 各自怎样计算，见[三份来源算法逻辑](../../docs/architecture/SLX_PYTHON_PLC_TECHNICAL_ROUTES_2026-12-03.md)：分别说明在线辨识、低压/过载分支、P/Q 公式、储能动态及具体算例。

2026-12-03 当前实施先读[四测量反馈与启动恢复交接](../../docs/management/PLC_SLX_RECOVERY_DELIVERY_2026-12-03.md)、[技术框图与控制说明](../../docs/reports/BESS_SLX_CONTROL_IMPLEMENTATION_2026-12-03.md)及[SOC 扫描](../../docs/reports/BESS_SOC_SWEEP_2026-12-03.md)。新版已原生构建、USB 下装并独立读回 17 文件；仿真服务当前未启动，等待重连的真机状态以新交接的验收记录为准。原[诊断检查点](../../docs/management/PLC_REPRODUCTION_HANDOFF_2026-12-03.md)和[上电分析](../../docs/reports/EASY521_POWER_ON_DIAGNOSIS_2026-12-03.md)按其时间范围保留，旧清单不能代替新 profile。

2026-12-02 重装恢复与 AI 接手先读[总交接](../../docs/management/REINSTALL_HANDOFF_2026-12-02.md)。最新设备快照截至 17:23：读故障经明确恢复后完成周期 281→428、P=0/Q≈0.255；SOC/Pess/Qess 反馈仍待补齐。以下较早验收保留各自阶段和日期，不能代替最新运行状态。

本目录统一定位储能自适应控制器的源码、协议、测试、部署和数据。本台 Easy521 已完成 WSL 原生应用构建、USB 下装/独立读回，并由真实 PLC 经以太网处理 PC 合成测量，39 帧策略验收通过。完整证据见[真机验收报告](../../docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md)。

2026-12-02 恢复设备后，**PLC NET2 主动读取仿真机 `192.168.5.13:502` → 原 ST 策略 → P/Q 分开写回确认**已实际跑通，电脑只通过 USB 下装和监控。最终持续版 18 文件下装、17 文件独立读回一致，USB 最后采样已完成 279 轮，最后观察段周期从 258 增至 279、无引擎/TCP/控制错误，平均吞吐约 195 ms/轮。当前正常工况 Pcmd=Qcmd=0、Mode=0，20 帧输出均有效；非零调节和电压稳定效果另验。PLC 留在 RUN 自主运行。详见[本次真机验收](NET2_ACCEPTANCE_2026-12-02T0850Z.json)。[此前待验状态](NET2_DELIVERY_STATUS_2026-12-02.json)、[早期状态](NET2_USB_STATUS_2026-12-02.json)与[耗时复盘](../../docs/management/PLC_NET2_REVIEW_2026-12-02.json)按当时事实保留。下图仅说明 2026-12-01 的台架验收拓扑。

```mermaid
flowchart LR
    PC[电脑：合成七个测量] -->|以太网：D100–D118，已实测| PLC[Easy521：ST策略]
    PLC -->|Pcmd / Qcmd / Mode| CHECK[电脑：采集与独立期望比较]
    ST[PLC源码] --> BUILD[WSL原生构建与完整应用]
    BUILD -->|USB：18 文件下装，17 文件独立核对| PLC
    CHECK --> DATA[.plcidf/bess_supervisor/运行记录]
```

现有源码、厂商工程和历史设备证据保留原路径；四份根目录模型和文档按[2026-12-02 整理记录](../../docs/management/REPOSITORY_LAYOUT_2026-12-02.md)归位，原始内容不变。`project-index.json` 是资产索引，**不是** `plcidf.json` 可部署工程，不支持直接对本目录运行 `plcidf build/flash`。本轮使用新的独立 native 构建/打包/部署工具，并将构建候选与设备成绩分别记录；结果只覆盖本台设备和继承模板 profile。

## 从这里进入

最新扰动过程、Q 指令报文、完整周期与每笔写入耗时，见[运行过程与时序记录](../../docs/management/PLC_NET2_OPERATION_2026-12-02.md)和[结构化日志](OPERATION_LOG_2026-12-02.json)。外部四个有效测量已核实；当前后部 SOC/Pess/Qess 三槽仍为零，完整储能反馈接法尚未等价于原 SLX，不能把通信成功视为全部控制目标达成。

继续 NET2 联调时先读[最新真机验收和部署位置](NET2_ACCEPTANCE_2026-12-02T0850Z.json)，再参考[此前交接与恢复命令](../../docs/management/PLC_NET2_HANDOFF_2026-12-02.md)。此前的 `ready-*` 已被新版本替代：最终版本修正 CONNECT Done/Busy 判定，并把本地邮箱等待阈值从 20 扫描改为 200 扫描，避免健康网络周期中重置原策略状态。[旧交接清单](../../docs/management/PLC_NET2_HANDOFF_2026-12-02.json)保留历史哈希，不替代本次实际部署的构建/manifest。

| 用途 | 唯一入口 / 路径 | 边界 |
| --- | --- | --- |
| NET2 / USB 本轮进展 | [最新真机验收](NET2_ACCEPTANCE_2026-12-02T0850Z.json) / [客户端 USB 监控](../../tools/observe_bess_native_client_usb.py) | 自主读算写已通过正常工况验收；控制效果和最坏时延另验 |
| 技术框图与输入输出 | [技术说明](../../docs/architecture/BESS_CONTROL_TECHNICAL_OVERVIEW_2026-12-02.md) / [四页 PDF](../../docs/architecture/assets/bess-control-2026-12-02/bess-control-technical-diagrams.pdf) | 突出监督控制核心：7 路业务输入、2 路功率指令；模型、内部状态与现场接口分开 |
| 新模型本轮交付 | [交付报告](../../docs/management/SLX_PLC_DELIVERY_2026-12-02.md) | 来源审查、工具、实际本地 ST 和安装验收已完成；现场闭环另验 |
| 新模型来源核对 | [data 原始输入](../../data/README.md) / [静态审查](../../docs/reports/SLX_CONTROL_AUDIT_2026-12-02.md) / [机读审查](model-audit.json) | 新旧三个函数原文相同；控制核心有对应实现，原电路没有运行 |
| PLC 职责与时序 | [设计报告](../../docs/architecture/BESS_PLC_DESIGN_2026-12-02.md) / [预算模板](timing-budget.example.json) / [检查工具](../../docs/usage/SLX_INSPECTION.md) | 配置、解析推导、本地 ST 与现场实测分开；未知时限保持 null |
| 项目汇报 | [阶段建设报告](../../docs/reports/PLC_IDF_PROJECT_REPORT_2026-12-01.md) / [我来在线版](https://www.wolai.com/cgeUxDcySHoEkucAdqeBgY) | 通用框架定位、技术路径与本轮案例成果 |
| 正式设备联调准备 | [需求与验收清单](../../docs/requirements/FORMAL_DEVICE_INTEGRATION_2026-12-01.md) / [工程量离线预览](COMMISSIONING.md) | 协议和接法待明确；先核对单位、基准及方向，预览无设备访问 |
| 当前需求 | [需求与验收](../../docs/requirements/BESS_PLC_REFACTOR_2026-12-01.md) | 包含本轮 PC 合成测量拓扑和未知连接条件 |
| 当前任务 | [任务与分工](../../docs/management/BESS_PLC_TASKS_2026-12-01.md) | 代理分派与统筹验收 |
| 机器可读索引 | [project-index.json](project-index.json) | 源码/协议/验证/部署/数据定位，未知身份保留 null |
| 原算法与参数 | [modbus_realtime.py](../../modbus_realtime.py) | 原用户文件；Tkinter、CSV、网络和算法混合，不直接导入运行 |
| 原模型与说明 | [ieee33_bess_adaptive_R2022b.slx](models/ieee33_bess_adaptive_R2022b.slx) / [模型框图.docx](models/模型框图.docx) / [目录说明](models/README.md) | 既有模型资产，原始字节保留；模型存在不证明本次运行 |
| 原教程与报告 | [AutoShop 入门](../../docs/usage/README.md) / [旧代码编写和测试报告](../../docs/reports/legacy/README.md) | 原内容与观察日期保留；旧根路径见迁移记录 |
| 通用 PLC 算法 | [FB_BESS_AdaptiveSupervisor.st](../../plc/FB_BESS_AdaptiveSupervisor.st) | LREAL 参考，不直接用于 Easy521 LiteST |
| Easy521 PLC 算法 | [Easy521 源码与变量表](../../plc/easy521/README.md) | REAL32；新 native profile 已经真实设备策略验收 |
| 历史 binary64 接口 | [modbus_register_map.csv](../../plc/modbus_register_map.csv) | 原 Python 客户端读 0–27，写指令 28–35 |
| REAL32 候选接口 | [modbus_register_map_real32.csv](../../plc/easy521/modbus_register_map_real32.csv) | 输入 0–13，输出 14–17；当前硬件映射尚未确认 |
| PC 测量 / PLC 策略邮箱 | [MAILBOX_PROTOCOL.md](MAILBOX_PROTOCOL.md) / [回环配置](config/bench.loopback.example.toml) | 本次实际使用 D100–D118 / D200–D211；含帧序号、有效位、超时与 Mode |
| 最新真机交付 | [完整原生应用与网口验收](../../docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md) | 18 文件下装、17 文件独立核对、状态/心跳、39 帧及 30 步 PC 模型 |
| 前阶段现场记录 | [首阶段](../../docs/management/BESS_PLC_STATUS_2026-12-01.md) / [第二阶段](../../docs/management/BESS_NATIVE_DEPLOYMENT_STAGE2_2026-12-01.md) | 保留早期失败、网络读通、备份和候选审计的当时事实 |
| 算法编译阶段证据 | [2026-12-01 验证报告](../../plc/easy521/VALIDATION_2026-12-01.md) | 实际 ST 本地执行与 ARM 对象；后续硬件成绩另记 |
| 历史厂商资产 | [AutoShop 三工程](../../plc/easy521/autoshop/) / [备份](../../plc/backups/) | 原貌保留，仅作历史比较；TEST 不得下载到真机 |
| 反馈记录 | [反馈工具说明](../../docs/FEEDBACK_CAPTURE.md) | 人工观察与设备读回分开；源码/构建/部署/目标均需绑定 |
| 数据组织 | [DATA_LAYOUT.md](DATA_LAYOUT.md) | 全仓库数据位置、新运行目录和公开证据规则 |
| 原有资产全量盘点 | [catalog-summary.json](catalog-summary.json) / [asset-catalog.csv](asset-catalog.csv) | 基线 HEAD 的所有跟踪文件，含大小和 Git 内容对象标识 |

## 算法核对

在仓库根目录运行以下离线验收。Easy521 数值验证另需 `numpy`；它是测试依赖，不要求装进 PLC。

```bash
python3 plc/verify_reference.py
python3 plc/tests/run_full_validation.py
python3 -m pip install numpy
python3 plc/easy521/tests/run_easy521_validation.py
```

这些脚本包含 Python 基准与软件镜像，不能单凭通过就声称 ST 经目标编译器执行。本轮另有[实际 ST 本地工程](../../examples/open_linux/bess_supervisor/)和[邮箱工程](../../examples/open_linux/bess_supervisor/mailbox/)，真实 MatIEC/GCC 编译执行分别通过 9 场景/34 断言和 7 场景/57 断言，长序列 3128 扫描对照结果见[本次记录](../../docs/management/BESS_PLC_STATUS_2026-12-01.md)。算法参数周期是 5 ms，原 GUI 的 20 ms 调度不是 PLC 周期验收；本地通过也不证明 Easy521 已执行。

## 预览 PC 合成测量

以下使用本地回环模板，仅生成反向功率输入帧，不连接设备：

```bash
python3 tools/bess_modbus.py exercise \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --values 1 -1.2 .2 1.1 .6 0 0 --sequence 1 --enable
```

工具不在本地计算控制策略。已部署新应用的实际映射是 **D100–D118 输入、D200–D211 输出**；旧默认 monitor 的 D0–D18 REAL32 表不适用。原 fbBESS 202 B 内存已复用为紧凑 113 B 状态，不能按旧 AutoShop FB 成员表解读。详细帧布局、复位/超时见 [MAILBOX_PROTOCOL.md](MAILBOX_PROTOCOL.md)；真实会话和地址证据以[最终报告](../../docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md)为准。

## USB 只读监控

NET2 客户端的诊断监控读取 D220–D251，显示读取代次、控制提交、P/Q 确认、连接错误和已完成周期。下列命令默认预览；设备可用后增加 `--execute`。它不写 PLC、不控制 CPU、不参与策略计算：

```bash
.venv/bin/python tools/observe_bess_native_client_usb.py --samples 20 --interval-ms 200 --timeout-s 15
```

以下命令在仓库根目录执行，默认只预览；增加 `--execute` 自动准备 USB 并采集 20 帧。只读取 D200–D211，不运行 PC 策略、不注入测量、不控制 CPU。

```bash
.venv/bin/python tools/observe_bess_usb.py --samples 20 --interval-ms 200 --timeout-s 15
```

原始报文与逐帧解码可用 `--output <新的JSON路径>` 保存。监控按有界采样段运行，首个传输错误即停止，不自动重放；目前不是后台守护服务。烧录由统筹先结束监控、确认 USB 释放，再下装、读回核对并重新采样；工具尚未实现自动编程管理器。邮箱发布计数不等同于 NET2 连接、收发计数或仿真机实际响应。

## 数据与现场条件

新运行目录固定为 `.plcidf/bess_supervisor/<UTC-run-id>/`，本地原始报文和构建产物不进入 Git。公开日期报告只引用必要来源、哈希和结果；历史 `wsl-probe/`、`evidence/`、`plc/easy521/evidence/`、`logs/` 保留原址，归位的根目录旧报告见[历史报告入口](../../docs/reports/legacy/README.md)。

本轮验收结束时 PLC RUN、邮箱禁用、最后消费 seq=39、Pcmd=Qcmd=0，未驱动物理 I/O。USB `001:003` 当时为 Attached、CDC 已恢复；电脑 `192.168.1.10/24`，PLC `192.168.1.88:502`。39 帧均来自 PC 合成测量；没有真实仿真机硬件成绩，也未认证 CPU 永久身份、24 V 独立供电或硬实时性能。
