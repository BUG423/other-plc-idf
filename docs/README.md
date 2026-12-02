# docs — 文档总导航

本目录是 PLC-IDF（曾用名 py2plc）的全部成文知识的入口。按「侦察 → 需求 → 架构 → 研究」分阶段组织；
仓库其余专题文档（工具链、PLC 工程）见文末「docs 之外的文档」。

> 本项目曾用名 py2plc，历史档案沿用原名。

## 导航总表

| 分区 | 路径 | 状态 | 一句话 |
|---|---|---|---|
| 重装前交付与 AI 接手 | [2026-12-02 总交接](management/REINSTALL_HANDOFF_2026-12-02.md) | 当前恢复入口 | 今日完整成果、最后设备快照、反馈/实时性待办及私有证据 |
| NET2 扰动和耗时记录 | [运行过程与策略核对](management/PLC_NET2_OPERATION_2026-12-02.md) / [结构化日志](../projects/bess_supervisor/OPERATION_LOG_2026-12-02.json) | 当前周期约 0.20s，P/Q写事务观察估计约58/55ms | 记录非零Q实际报文、瞬态故障与恢复；明确四外部量与未补齐的储能反馈边界 |
| NET2 自主闭环与交接 | [最新真机验收](../projects/bess_supervisor/NET2_ACCEPTANCE_2026-12-02T0850Z.json) / [此前交接](management/PLC_NET2_HANDOFF_2026-12-02.md) / [耗时复盘](management/PLC_NET2_REVIEW_2026-12-02.json) | 最终持续版已真实读算写，最后采样完成 279 轮 | USB 下装及监控、独立文件核对、正常工况控制；非零调节效果与硬实时另验 |
| 控制策略技术框图 | [技术说明与输入输出](architecture/BESS_CONTROL_TECHNICAL_OVERVIEW_2026-12-02.md) / [四页图件 PDF](architecture/assets/bess-control-2026-12-02/bess-control-technical-diagrams.pdf) | 模型/算法/部署边界分别标注 | 模型全景、核心接口、策略流程和技术路线；附单位、方向、配置/状态及现有邮箱范围 |
| 新 SLX 策略与 PLC 设计 | [本轮交付](management/SLX_PLC_DELIVERY_2026-12-02.md) / [确认需求](requirements/SLX_TO_PLC_2026-12-02.md) / [来源审查](reports/SLX_CONTROL_AUDIT_2026-12-02.md) / [设计与时序](architecture/BESS_PLC_DESIGN_2026-12-02.md) / [工具](usage/SLX_INSPECTION.md) | 静态来源、本地 ST 与独立安装通过 | 原电路不改、不安装 MATLAB；现场接口与实时上界待验 |
| USB 自动准备 | [使用说明](usage/USB_AUTOMATION.md) / [真实验收](management/USB_AUTOMATION_2026-12-02.md) | 已接入原生命令并通过真实只读查询 | 自动 AutoBind/附加/权限核验，业务操作与主机状态分别报告 |
| 目录与原始资料 | [2026-12-02 目录整理](management/REPOSITORY_LAYOUT_2026-12-02.md) / [模型与逻辑图](../projects/bess_supervisor/models/README.md) | 四份资料原字节迁移 | 新旧路径、SHA-256、历史链接与保留范围 |
| 使用教程与旧报告 | [使用说明入口](usage/README.md) / [AutoShop 入门教程](usage/AutoShop_Easy521入门教程.md) / [旧报告入口](reports/legacy/README.md) | 历史内容原貌保留 | 教程与旧报告从根目录归位；当前能力以现行项目入口和日期验收为准 |
| BESS 统一调试入口 | [本轮交付](management/BESS_WORKFLOW_CLI_2026-12-01.md) / [工程量预览](../projects/bess_supervisor/COMMISSIONING.md) / [只读观测](../projects/bess_supervisor/MAILBOX_PROTOCOL.md#只读观测) | 软件与独立安装通过 | prepare/observe 命令、输入文件保护、有界只读采样与原始异常记录 |
| 项目阶段汇报 | [PLC-IDF 项目阶段建设报告](reports/PLC_IDF_PROJECT_REPORT_2026-12-01.md) / [在线页面](https://www.wolai.com/cgeUxDcySHoEkucAdqeBgY) | 2026-12-01 汇报 | 项目定位、总体方案、阶段成果、实施边界与下一阶段安排 |
| 正式设备接入准备 | [需求与验收任务](requirements/FORMAL_DEVICE_INTEGRATION_2026-12-01.md) | 离线准备 | 按接口识别、量纲校验、禁用控制和受控闭环分阶段验收 |
| BESS 原生应用真机交付 | [最终验收](management/BESS_NATIVE_HARDWARE_2026-12-01.md) / [项目入口](../projects/bess_supervisor/README.md) / [需求](requirements/BESS_PLC_REFACTOR_2026-12-01.md) | 本设备 WSL 应用与真实网口通过 | 18 文件 USB 下装、17 文件独立核对、STOP/RUN状态确认、39 帧 PLC 策略和 30 步 PC 合成模型；真实仿真机与硬实时另验 |
| BESS 本轮早期阶段 | [首阶段](management/BESS_PLC_STATUS_2026-12-01.md) / [第二阶段](management/BESS_NATIVE_DEPLOYMENT_STAGE2_2026-12-01.md) / [原任务表](management/BESS_PLC_TASKS_2026-12-01.md) | 历史阶段快照 | 保留早期 USB 备份失败、网络连通与原生候选形成时的事实，后续成绩见最终验收 |
| 2026-10-19 真机故障与恢复记录 | [research/firmware/39-native-download-fault-2026-10-19.md](research/firmware/39-native-download-fault-2026-10-19.md) | 历史：17 文件原生下装读回一致，STOP 已读回；RUN 失败 | 当次用户报告 ERR 红灯，重接后 Linux/Windows 查询均超时；原程序备份已准备，恢复未完成。当前状态另验 |
| 故障后的软件修正 | [40 对齐](research/firmware/40-unaligned-external-memory-2026-10-19.md) / [41 诊断](research/firmware/41-fixed-error-diagnostics-2026-10-19.md) / [42 状态等待](research/firmware/42-explicit-state-wait-2026-10-19.md) | 离线编译、协议与替身测试已完成 | 故障定因、修正版运行与故障码仍待真机证据 |
| 原生USB真机读取 | [research/firmware/25-native-linux-device-reads-2026-10-19.md](research/firmware/25-native-linux-device-reads-2026-10-19.md) | 本设备8次固定读实测通过 | 接口1更正、状态/标志/变化时钟与host恢复；没有原生下载或CPU写操作 |
| 原生并行开发初批 | [research/firmware/22-linux-foid-packaging-2026-10-19.md](research/firmware/22-linux-foid-packaging-2026-10-19.md) / [23](research/firmware/23-linux-st-abi-2026-10-19.md) / [24](research/firmware/24-linux-native-usb-2026-10-19.md) | FOID检查、受限ST→ARM和原生USB后端已实现 | 当批真机读取待共享，后续见25；完整配置生成/下装与ARM执行继续开放 |
| 现场反馈 | [FEEDBACK_CAPTURE.md](FEEDBACK_CAPTURE.md) | 离线CLI已集成 | 人工记录、真实仪器记录校验、多轮摘要与未知身份 |
| 负载接线 | [usage/EASY521_LOAD_WIRING.md](usage/EASY521_LOAD_WIRING.md) | 官方图已核对 | A9输入SS、B9输出COM、TN/TP极性与现有闪灯程序边界 |
| 最新Linux验证 | [research/firmware/21-linux-existing-global-bindings-2026-10-19.md](research/firmware/21-linux-existing-global-bindings-2026-10-19.md) | 本地闭环及受限对象后处理已实测 | 真实编译/运行/监控/停止；固定8项绑定消除符号差异，完整Easy521原生下装仍开放 |
| Easy521 AI闭环 | [requirements/EASY521_AI_LOOP_2026-10-19.md](requirements/EASY521_AI_LOOP_2026-10-19.md) / [architecture/ADR-0005-easy521-ai-control-loop.md](architecture/ADR-0005-easy521-ai-control-loop.md) | 2026-10-19需求与设计 | Linux终态、Windows过渡、规范注释及人工观察/仪器反馈 |
| 最新真机实验 | [research/firmware/20-powered-led-bench-2026-10-19.md](research/firmware/20-powered-led-bench-2026-10-19.md) | 24 V 台架灯程序已下装并校验 | 独立状态/时钟读取、用户确认Y0闪烁及STOP后熄灭；Windows桥接与字节追溯边界单列 |
| 此前软件与协议交付 | [management/EASY521_AI_FOLLOWUP_2026-10-19.md](management/EASY521_AI_FOLLOWUP_2026-10-19.md) | 日期阶段快照 | GCM调用链更正、Linux链接、GVT解析与反馈工具；供电后的新事实见上行 |
| WSL 可行性侦察（总纲） | [wsl-feasibility/00-synthesis-and-roadmap.md](wsl-feasibility/00-synthesis-and-roadmap.md) | ✅ 定稿 2026-10-16 | **先读这篇**：三条能力链可行性结论速览、关键事实、已建资产清单、P1~P4 路线图与安全红线 |
| WSL 可行性侦察 · 协议 | [wsl-feasibility/01-protocol-facts.md](wsl-feasibility/01-protocol-facts.md) | ✅ 定稿 2026-10-16 | 官方手册硬事实：Modbus TCP 从站映射（D0-D7999 ↔ FC03）、USB CDC 端点拓扑、串口/以太网规格，全部标注页码出处 |
| WSL 可行性侦察 · 生态 | [wsl-feasibility/02-opensource-ecosystem.md](wsl-feasibility/02-opensource-ecosystem.md) | ✅ 定稿 2026-10-16 | 联网开源生态调研：四条通道公开程度分级评级、autoshop-mcp 等可借鉴项目逐仓核实、可信度标注 |
| WSL 可行性侦察 · 实测 | [wsl-feasibility/03-wsl-probe-results.md](wsl-feasibility/03-wsl-probe-results.md) | ✅ 定稿 2026-10-16 | WSL 环境只读实测：WSL→Windows 被防火墙静默丢弃、代理 TUN「假连接」陷阱、USB/RTU 探测执行与红线遵守记录 |
| 需求 | [requirements/SPEC.md](requirements/SPEC.md) | v0.2 设计草案，含 2026-10-17 勘误 | 功能与验收目标；多数尚待实现 |
| 架构 | [architecture/ARCHITECTURE.md](architecture/ARCHITECTURE.md) | v0.2 设计草案，含实现边界说明 | 后端分层与接口设计；签名草案不等同于现有 API |
| 原生多目标架构 | [architecture/ADR-0002-native-multitarget.md](architecture/ADR-0002-native-multitarget.md) | 已部分实装，完整迁移待完成 | Easy521 兼容研究与自控开放运行时并行；目标、设备、传输及 BSP 分离 |
| 三路线并行交付 | [management/PARALLEL_DELIVERY_2026-10-17.md](management/PARALLEL_DELIVERY_2026-10-17.md) | 首个开放 ST 后端已实测 | Linux 真实编译/执行/停止，厂商应用与通用固件检查工具、测试与后续任务 |
| 实施与验收 | [management/PLAN.md](management/PLAN.md) | 2026-10-17 执行基线 | 第一性原理需求、任务依赖、里程碑、分工与完成定义 |
| 进展与任务 | [management/PROGRESS.md](management/PROGRESS.md) / [tasks.json](management/tasks.json) | 随里程碑更新 | GitHub 同步、测试结果、未完成与现场依赖 |
| 历史现场验证 | [management/LIVE_VALIDATION_2026-10-17.md](management/LIVE_VALIDATION_2026-10-17.md) | 2026-10-17阶段快照 | USB 真机识别、CLI 正负编译；后续下载与独立USB进展见最新交付 |
| 独立分发 | [management/DISTRIBUTION.md](management/DISTRIBUTION.md) | 已实际验收 | sdist、wheel、运行依赖与仓库外安装验证 |
| 架构审计 | [reviews/ARCHITECTURE_REVIEW_2026-10-17.md](reviews/ARCHITECTURE_REVIEW_2026-10-17.md) | 2026-10-17 | 需求/实现追溯与优先级 |
| 实现审计 | [reviews/IMPLEMENTATION_AUDIT_2026-10-17.md](reviews/IMPLEMENTATION_AUDIT_2026-10-17.md) | 2026-10-17 | 真实软件能力、P0 修复、回归及独立打包缺口 |
| 协议与固件研究 | [research/README.md](research/README.md) | 公开/离线研究已有结果；真机抓包未启动 | 四路线比较、ARM ELF 证据与历史结论勘误 |

侦察档案（wsl-feasibility/00~03）为原地产物：**只增不改**；修正以新条目或附录形式追加。

阅读顺序：先读实施计划和两份评审，再按需查看需求/架构目标及历史证据。历史调查中的“全网零实现”“RTU 完全证伪”“USB 自述确认芯片”等表述已由 [2026-10-17 复核](research/firmware/03-feasibility-assessment-2026-10-17.md) 限定证据强度，不作为当前确定事实。

## docs 之外的文档

| 文档 | 内容 |
|---|---|
| [projects/bess_supervisor/](../projects/bess_supervisor/README.md) | 本轮 BESS 工程、全量基线资产清单和新运行数据规范 |
| [wsl-tools/README.md](../wsl-tools/README.md) | 虚拟 Easy521 + 只读监测工具链详解（命令、参数、测试、切真机指南） |
| [plc/README.md](../plc/README.md) | BESS 储能算法资产总览与验证结论 |
| [plc/easy521/README.md](../plc/easy521/README.md) | Easy521 移植工程说明（ST 源码、AutoShop 三工程、导入表） |
| [plc/easy521/HARDWARE_COMMISSIONING_REPORT.md](../plc/easy521/HARDWARE_COMMISSIONING_REPORT.md) | 真机硬件调试报告（含 USB 下载通道验证） |
| [plc/easy521/evidence/](../plc/easy521/evidence/) | 硬件验收证据：编译/下载/监控截图与回归清单（只增不改） |
| [wsl-probe/](../wsl-probe/) | USB/RTU/网络探测脚本与原始数据（只增不改） |
| [../README.md](../README.md) | 仓库门面：定位、状态板、快速开始、安全红线 |
