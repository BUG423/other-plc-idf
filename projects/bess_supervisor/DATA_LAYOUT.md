# BESS 数据位置与归档规范

本规范整理全仓库数据的用途与去向。历史设备证据、源码和厂商工程保持原址，新增产物按用途归档；四份根目录模型和文档已按[2026-12-02 目录整理记录](../../docs/management/REPOSITORY_LAYOUT_2026-12-02.md)归位，文件名与原始字节不变。工具默认路径和厂商工程相对引用继续保留。厂商工程内部的临时文件不能仅凭文件名删除，它们已属于历史证据快照。

## 全仓库位置映射

| 数据类别 | 当前路径 | 本轮处理 / 后续位置 |
| --- | --- | --- |
| 控制策略原始输入 | `modbus_realtime.py` | 保留用户现有内容；每轮记录工作区原始字节 SHA-256 |
| 模型与原始说明 | `projects/bess_supervisor/models/` | SLX 与 Word 原文件归位；统一从项目索引定位，不以模型存在推断已运行 |
| 原 AutoShop 教程 | `docs/usage/AutoShop_Easy521入门教程.md` | 原始字节保留；旧根相对链接见使用说明入口和迁移记录 |
| 原 PLC 代码编写与测试报告 | `docs/reports/legacy/PLC控制代码编写与测试报告.md` | 原始内容和历史观察日期保留；当前能力另见新验收报告 |
| PLC 通用参考 | `plc/*.st`、`plc/modbus_register_map.csv` | 通用 LREAL；与 Easy521 的 REAL32 分开 |
| Easy521 文本源码和变量 | `plc/easy521/*_body.st`、`*_variables.csv`、导入表、REAL32 映射 | 修改源码和变量契约须同步，目标部署另验 |
| AutoShop 原生工程快照 | `plc/easy521/autoshop/BESS_E521_{DEV,TEST,BENCH}/` | 历史比较资产，原位保留；不作为本轮 WSL 原生完成证明 |
| 原程序备份 | `plc/backups/` | 原位保留；恢复是独立设备动作 |
| 应用工具代码 | `src/plc_idf/`、`tools/`、`wsl-tools/`、`plc/tools/` | 依据入口定位；`wsl-tools` 历史名称不代表 Windows 编译是当前目标 |
| 软件测试与样例 | `src/plc_idf/tests/`、`tools/tests/`、`wsl-tools/tests/`、`plc/tests/`、`plc/easy521/tests/`、`examples/` | 按静态、软件镜像、回环、实际编译执行分别说明 |
| 历史连接原始探测 | `wsl-probe/` | 原貌保留，不能删除失败或标记 INVALID 的结果 |
| 历史公开设备证据 | `evidence/`、`plc/easy521/evidence/`、`docs/management/evidence/`、`docs/research/firmware/*.json` | 按原观察日期引用，修正写新报告 |
| 既有运行/自动化记录 | `logs/autoshop-vendor/` | 保留已跟踪记录；新运行结果归 `.plcidf/bess_supervisor/` |
| 需求、架构、研究和交付 | `docs/`、`plc/*REPORT.md` | 现行导航与新日期文档；已发布实验报告不覆盖 |
| 本轮项目配置与资产索引 | `projects/bess_supervisor/` | 配置模板、数据分类和可审阅入口；不存现场密钥与原始厂商镜像 |
| 新编译/运行/设备记录 | `.plcidf/bess_supervisor/<UTC-run-id>/` | 已由根 `.gitignore` 忽略；原始资料本地保存，公开摘要单独选择 |
| 包、依赖、CI、许可和治理 | 根元数据、`.github/`、`AGENTS.md` | 保持现有入口，许可名称不变 |

所有基线跟踪文件均列入 [asset-catalog.csv](asset-catalog.csv)。清单按用途分类，包含路径、字节数和 `git_blob_oid`；后者是基线 Git 内容对象标识，不是运行时原始字节 SHA-256，也不证明工作区没有修改。范围、时间和汇总见 [catalog-summary.json](catalog-summary.json)。这两份基线清单保留迁移前路径；当前模型和文档位置见 [project-index.json](project-index.json)及[迁移映射](../../docs/management/REPOSITORY_LAYOUT_2026-12-02.md)。新建文件通过本目录和根文档索引定位；该基线清单不是不断改写的实时状态表。

## 新运行记录目录

每次测试使用独立 UTC 标识，例如 `20261201T060000Z`。以下是组织约定；文件由实际执行工具创建，不存在的结果不能预先标记成功。

```text
.plcidf/bess_supervisor/<UTC-run-id>/
├── provenance.json       # 源码/构建/部署候选/目标与环境绑定
├── build/                # 原生编译日志、产物清单、实际编译器版本
├── transport/            # 注入测量、原始报文、读回与解码记录
├── feedback/             # PLC输出、独立期望、比较及人工观察引用
└── summary.json          # 各验证层结果、unknown与后续条件
```

单轮数据至少记录：需求版本、采集 UTC 时间、原始输入帧和来源、已知源码 SHA-256、构建 ID、部署候选 ID、目标身份、连接位置、测试类型、每步结果与未知原因。未知构建/部署/身份字段明确 `null`；IP 和 USB BUSID 是定位信息，不能代替设备序列号或程序绑定。

## 反馈的含义

- **PC 合成输入**：人为生成的测量值，不是真实电网观测。
- **Python 独立期望**：算法基准运算结果，不是 PLC 实际输出。
- **命令寄存器读回**：证明读到的数据，不能证明 PLC 执行、CPU RUN、应用一致或物理响应。
- **PLC 策略输出**：须关联已运行 PLC 程序，才能用于验证策略；Pcmd/Qcmd 与 Mode/辨识诊断分别采集。
- **真实仿真机反馈**：本轮没有独立仿真机硬件，不能给出此等级成绩。
- **人工观察**：独立标注来源与时间，不能自动转换成设备状态读回。

写入发起后结果未知时保留 `unknown`。不自动重发、重连后重放，也不因读取失败而声明设备没有改变。每次连接/请求有明确超时。

## 公开与私有边界

源码、协议来源、必要局部结构、哈希、软件场景和日期结论可以进入仓库。厂商原始二进制、完整 PDB、完整反汇编和系统镜像不新增提交。新公开证据应去除凭据与无关个人路径，保留原始私有文件的哈希和必要出处；不得删改历史失败记录来整理版面。
