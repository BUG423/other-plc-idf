# PLC IDF 重装前交付与 AI 接手记录

交付范围更新：用户最终要求仅保存核心代码与交付说明。本轮没有制作数据库、原始资料、完整对话或本机运行目录备份；下文列出的独立备份项用于说明Git不包含的运行依赖，不代表这些资料已备份。

整理日期：2026-12-02，北京时间。仓库为 `BUG423/other-plc-idf`，只维护 `main`。整理前代码基线为 `6645701ac8027a6357383c388405fe0e37f9f198`；当前工作区成果与本文随本轮提交交付，最终提交号及远端核验见统一交付清单。

**今天已完成本台 Easy521 经 NET2 主动读取仿真机、执行原 ST 监督策略、分别写回 P/Q 的真实多轮通信。尚未完成 SLX 整体闭环等价、SOC/储能功率反馈接入和硬实时验收。** 最新设备证据截至 17:23；本次重装整理没有访问 PLC，不能把历史快照当成此刻状态。

## 接手阅读顺序

1. [协作规则](../../AGENTS.md)、本文、[BESS 工程入口](../../projects/bess_supervisor/README.md)。不新建分支或 worktree；设备操作和提交推送由统筹串行协调。
2. [今天的运行过程与策略核对](PLC_NET2_OPERATION_2026-12-02.md)、[结构化运行日志](../../projects/bess_supervisor/OPERATION_LOG_2026-12-02.json)、[17:23 续运行记录](../../projects/bess_supervisor/CONTINUE_2026-12-02T0921Z.json)。较早的 `PLC_NET2_HANDOFF` 是阶段快照，其中待完成的自主通信链路已由后续证据推进。
3. [SLX 来源审查](../reports/SLX_CONTROL_AUDIT_2026-12-02.md)、[PLC 设计与时序](../architecture/BESS_PLC_DESIGN_2026-12-02.md)、[模型工具交付](SLX_PLC_DELIVERY_2026-12-02.md)。控制核一致与整个储能/电路闭环一致分别判断。
4. [USB 自动化说明](../usage/USB_AUTOMATION.md)、[真实只读验收](USB_AUTOMATION_2026-12-02.md)、[资料迁移表](REPOSITORY_LAYOUT_2026-12-02.md)。旧 USB 地址、网段和 D 区布局不能直接沿用。

## 本轮代码和文档交付

| 范围 | 已形成的成果 | 实际验证范围 |
| --- | --- | --- |
| BESS 控制器 | REAL32 ST、邮箱、本地 ST 工程、ARM 编译及应用封装/下装工具 | 12 月 1 日 18 文件下装、17 文件独立核对、39 帧策略及 30 步 PC 合成模型通过；不外推至任意机型/工程 |
| NET2 主动客户端 | `tools/bess_native_*`、raw TCP 绑定、控制适配器、部署与 USB 诊断 | 12 月 2 日真实 PLC 自主读算写；P/Q 分两笔 FC16，不保证成对原子提交 |
| 模型与时序工具 | `plcidf model inspect`、`plcidf bess timing-check`、来源审查和图件 | 静态来源检查、本地实际 ST 和独立安装通过；未运行 MATLAB 电路或测得最坏响应时间 |
| USB 主机准备 | `plcidf usb status/setup/ensure`、Linux 发现/权限与 Windows 助手 | 已有本机真实只读成功记录；业务默认预览，执行时重新识别目标 |
| 资料归位 | 原模型、Word、旧教程/报告迁移；BESS 索引、需求、架构与运行记录 | 四份迁移文件哈希不变，历史失败与日期保留 |

根目录 `modbus_realtime.py` 混合 GUI、网络和记录行为，不直接导入运行。此次 `.gitattributes` 仅将该来源文件设为 `-text`，保留原 CRLF 字节、不改算法：当前 35176 字节，SHA-256 为 `49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c`。旧 Git 基线经 LF 规范化为 34479 字节，SHA-256 为 `bc6236712d79f6887ce1973f29bb4b292307bdc7e1e7678c76f031b6ece31394`。今天的来源/部署记录绑定前者，只保留逻辑相同的 LF 文件仍会破坏原证据关联。

## 最后设备快照和关键纠正

当时 NET2 对端为 `192.168.5.13:502`、unit 1，PLC 最后观察地址为 `192.168.5.88/24`。FC03 读取地址 0、数量 28，线协议为大端 binary64；分别向地址 28/4、32/4 写入 P、Q，控制精度为 REAL32。电脑仅经 USB 下装和诊断，最终客户端不依赖 PC 网络转发。

16:50 的修正将 native 状态保持超时由 20 改为 200 扫描，避免健康通信周期超过旧阈值时反复重置控制状态；没有改控制核或新提交年龄检查。当前已验 `stprog.o` SHA-256 为 `376c7ebca635b2f782ea40d11a24431fa80bc424524a2d5d6a93dabe38a49b45`，见[固定应用验收](../../projects/bess_supervisor/NET2_ACCEPTANCE_2026-12-02T0850Z.json)。

16:53 曾因越界输入进入 VALUE 故障锁。17:21 发现完成 7349 轮后停在读取通信故障，两次均核对当时无未决业务写后，明确 STOP/RUN 建立新会话。17:23 连续只读观察得到 30 帧，完成周期 281→428、未见通信或控制错误，最后输出约 `Pcmd=0、Qcmd=0.255`、低压模式，留机意图为 RUN。最后一帧 Q 仍正常处于 IN_FLIGHT，并不证明之后永远没有在途或未知事务。

实际外部测量只有 `Vpu/Pline/Qline/loading`。七参数槽中的 `SOC/Pess/Qess` 尚未正确接入，槽值 0 不能当真实 SOC 或实测储能功率。SLX 储能对象包含动态、延时与 SOC 积分，不能以当拍命令直接代替。原限值为 `Pmax=0.8、Qmax=0.4`；低压有功投入还要求足够的 Qcmd、实际 Qess、累计计数和 SOC 许可。当前有功未投入首先存在反馈/门控缺口，不能只归因于容量，或伪造 SOC 解锁。

PLC 实际构造的 Q 写报文已见 0.4、0.22348、0.254812；用户观察的 Q≈0.182 未同步抓帧，只能说与当时公式相符。曲线变平滑不等于单由控制器造成，也不等于电路稳定性通过验收。

USB 被动观察估计完整完成边界间隔平均约 197.9 ms，P/Q 请求到确认分别约 57.9/55.4 ms。名义 5 ms 扫描不同于完整通信周期；这些包含调度和 USB 观察误差的数值不构成最坏时延或硬实时保证。

## Git 之外必须保留的内容

**只从 GitHub 克隆不能恢复今天的原始设备证据和已下装候选。** `.plcidf/` 被忽略、约 1.4 GB，包含不可重复的原始采样、失败、备份和厂商派生构建快照，应整目录保存至私有备份。厂商原始二进制、完整 PDB/反汇编及系统镜像不新增进 Git。

| 位置 | 恢复用途 |
| --- | --- |
| `.plcidf/bess_supervisor/20261201T054554Z-usb-backup/` | 原 PLC 备份和 17 文件 baseline；恢复程序是另一次明确设备动作 |
| `.plcidf/bess_supervisor/20261202T053854Z-net2-live-integration/` | 早期候选、raw TCP 绑定元数据、SDK 局部解析和完整失败过程 |
| `.plcidf/bess_supervisor/20261202T082915Z-net2-resume/` | 已验应用 build/candidate、下装/独立读回、扰动、P/Q 报文和原始计时 |
| `.plcidf/bess_supervisor/20261202T092101Z-continue-plc/` | 最新读取故障、明确恢复和持续运行证据 |
| `.plcidf/usb_automation/20261202/` | 主机策略、Linux 权限、真实只读和首次失败/修正 |
| `.plcidf/model_audit/`、`.plcidf/abi-research/` | 模型源码导出、实际编译与 ABI 来源研究 |
| `examples/open_linux/bess_supervisor/.plcidf/` 及 `mailbox/.plcidf/` | 已有本地 ST 构建/运行记录 |
| `/home/zss/.cache/plcidf/matiec/` | 固定 MatIEC 工具链，可保留或按受控引导重新安装 |
| Windows AutoShop、驱动、usbipd 和主机规则 | 仓库外依赖，重新安装后核对；Linux 规则为 `/etc/udev/rules.d/70-plcidf-easy521.rules` |

native 候选校验绑定原绝对路径和不可变快照，优先恢复至 `/home/zss/workspace/repo_governance_work/other-plc-idf` 并保持字节；改路径时显式重建验证，不编辑旧清单绕过校验。SSH 私钥、Codex 原始历史归统一私有备份，不进入项目 Git。

## 恢复与下一步

1. 克隆 `main`，核对本轮交付提交及原 Python/模型哈希；恢复私有 `.plcidf` 及原路径。不要自动下装历史候选。
2. 用 Python 3.12 建新环境，执行 `python -m pip install -r requirements-ci.txt -e .`。安装 C/C++、Autoconf/Automake、Bison/Flex，以及 ARM 流程使用的 Clang/LLVM/LLD 20，参考 CI 核对固定 MatIEC。
3. 先跑软件回归、本地 ST 编译执行和默认预览；需要独占设备时重新核对身份、USB/NET2 拓扑、当前应用及未决业务写。写结果 UNKNOWN/PARTIAL 时不重放、归零或用 STOP/RUN 清锁。
4. 首要开发是确认四测量模式的 SOC/Pess/Qess 来源与时间语义，保留原核基线，补状态/反馈接口和独立场景。
5. 明确源采样时间、重复持有样本的计数语义、缺帧/慢帧、读取异常的有限恢复合同，分层验收网络、调度、电压/负载改善及储能实际响应。本次备份整理不扩展为现场修改。

## 本轮核验与对话整理

当前源树离线回归命令为 `python -m pytest src/plc_idf/tests wsl-tools/tests tools/tests -q -k 'not test_devices_real_readonly'`，退出码 0，进度标记为 **2528 项通过、71 项跳过**；真实 Windows/PLC 枚举显式排除，条件工具链用例按环境跳过。另设置 `PLCIDF_OPEN_LINUX_TOOLCHAIN=/home/zss/.cache/plcidf/matiec`，执行 `test_bess_st_runtime.py` 与 `test_bess_st_tcp.py`，实际本机 ST 编译运行及 localhost TCP **5 项通过**。没有运行设备业务命令，主机执行不代替 ARM/PLC 验收。

最新应用验收、运行日志及续运行记录引用的 34 处文件路径/哈希均核对一致；四份迁移资料与旧 Git 原字节一致，交接文档 12 个相对链接有效，改动空白检查通过。历史实际 ST、ARM 与真机成绩仍按各自日期和范围引用。

Codex 本机索引定位到项目及旧 `repos/other-plc-idf` 路径的 120 个任务记录，重点核对 12 月 1–2 日主任务和相关并行任务：模型审查、分发、资料归位、USB、NET2、扰动计时及最后续运行。重要纠正和待办已保留在本文和上述日期记录，原始对话不整体发布至 Git；原始历史中的凭据、环境细节和无关个人内容只应私有保存。
