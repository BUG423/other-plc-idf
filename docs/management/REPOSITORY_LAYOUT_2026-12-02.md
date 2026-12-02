# 根目录资料归位记录 — 2026-12-02

本记录说明四份根目录资料的实际归位、新旧路径和内容校验，适用于本仓库工作区。此次整理只调整资料位置和当前导航，没有执行编译、设备通信、应用下载或 CPU 控制；目录整理结果不能代替运行验收。

## 目录职责与变更

根目录普通文件从 **14 个减为 10 个**，包含隐藏配置文件，不计目录。模型和逻辑说明归入 `projects/bess_supervisor/models/`，使用教程归入 `docs/usage/`，旧报告归入 `docs/reports/legacy/`。四份原文件保留中文或既有文件名，没有删减内容。

| 迁移前根路径 | 当前路径 | 字节数 |
| --- | --- | ---: |
| `ieee33_bess_adaptive_R2022b.slx` | [projects/bess_supervisor/models/ieee33_bess_adaptive_R2022b.slx](../../projects/bess_supervisor/models/ieee33_bess_adaptive_R2022b.slx) | 70645 |
| `模型框图.docx` | [projects/bess_supervisor/models/模型框图.docx](../../projects/bess_supervisor/models/模型框图.docx) | 930009 |
| `AutoShop_Easy521入门教程.md` | [docs/usage/AutoShop_Easy521入门教程.md](../usage/AutoShop_Easy521入门教程.md) | 17996 |
| `PLC控制代码编写与测试报告.md` | [docs/reports/legacy/PLC控制代码编写与测试报告.md](../reports/legacy/PLC控制代码编写与测试报告.md) | 17031 |

根目录继续保留 `.gitignore`、`.plcidf.toml.example`、`AGENTS.md`、`LICENSE`、`MANIFEST.in`、`README.md`、`modbus_realtime.py`、`pyproject.toml`、`requirements-ci.txt`、`setup.py`。包配置、许可和协作入口仍按现有工具约定定位。

当前入口已更新：[根 README](../../README.md)、[文档导航](../README.md)、[PLC 说明](../../plc/README.md)、[BESS 入口](../../projects/bess_supervisor/README.md)、[资产索引](../../projects/bess_supervisor/project-index.json)和[数据规范](../../projects/bess_supervisor/DATA_LAYOUT.md)。各归档目录补充说明，便于在保留原文件的同时找到当前资料。

## 原始字节校验

迁移前后逐文件计算 SHA-256，结果一致：

| 文件 | SHA-256 |
| --- | --- |
| `ieee33_bess_adaptive_R2022b.slx` | `eee447e181b93f988a6ea37353e24e524a3a250769b3d526569a323d4ea33feb` |
| `模型框图.docx` | `35b8e8e80ab2ba6f816a4390fab4310cc1fb226e26467d48114a3394434924fb` |
| `AutoShop_Easy521入门教程.md` | `2fc2d313883d3149e3264f4d14d43ce74866c12e385f04966b15268eb84db92d` |
| `PLC控制代码编写与测试报告.md` | `2c6ff349e622d1af636d83064be4a0acff72acda4c3e09af44635918f4b969e6` |

这证明迁移未改变这四份资料的内容，不证明模型可在当前 MATLAB 环境运行、原教程命令仍适用或历史设备状态仍持续。

## 历史路径与当前链接

已发布的历史记录、原文件正文和基线盘点保持原貌。迁移前的 [asset-catalog.csv](../../projects/bess_supervisor/asset-catalog.csv)及[catalog-summary.json](../../projects/bess_supervisor/catalog-summary.json)继续记录当时路径，不作为实时文件位置表；当前路径以本表和 `project-index.json` 为准。`plc/VALIDATION_REPORT.md`、ST 源注释和 `docs/wsl-feasibility/` 中的原资料名称继续按其原日期解读。

旧教程和旧报告正文中的根相对链接未改。归档后直接按 Markdown 所在目录解析会找不到这些旧目标，当前可点击入口如下：

| 冻结正文中的旧链接 | 当前可点击入口 |
| --- | --- |
| `plc/easy521/autoshop/` | [AutoShop 历史工程](../../plc/easy521/autoshop/) |
| `plc/easy521/HARDWARE_COMMISSIONING_REPORT.md` | [历史连接与厂商验收报告](../../plc/easy521/HARDWARE_COMMISSIONING_REPORT.md) |

[使用说明入口](../usage/README.md)和[历史报告入口](../reports/legacy/README.md)也提供这些链接。教程中 `/mnt/e/Software/AutoShop/Manual/...` 的绝对路径属于原电脑资料位置，不随本次迁移改写；这些本机手册没有移入仓库。

## 路径依赖与保留范围

`modbus_realtime.py` 仍位于根目录，保留整理开始时的工作区原始字节，其 SHA-256 为 `49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c`。现有参考验证及冻结的构建/部署记录引用此路径，因此此次不迁移该文件；后续若调整，应单独设计并验证兼容入口和证据绑定。

检索当前 Python、配置、脚本及包入口，四份迁移资料没有被发现作为运行时读取路径；当前机器可读引用位于资产索引，已更新。外部 MATLAB 会话、人工收藏或仓库外脚本是否持有旧路径未知，需要按迁移表重新定位。原历史报告和源注释中的资料名称不构成可执行路径迁移证据。

`evidence/`、`wsl-probe/`、`logs/`、`plc/easy521/evidence/`、厂商工程及其他已发布记录保持原址和内容。本次没有修改源码、测试、打包文件或 USB 自动化文件，也没有新增兼容符号链接。

## 检查范围

检查覆盖四文件迁移前后字节数与 SHA-256、更新后的 JSON 语法和迁移资产位置、当前导航与新增说明的仓库相对链接。共检查 11 份 Markdown 的 205 处相对链接，其中 202 处当前链接目标存在，带片段的链接也已核对标题；冻结旧教程/报告正文的三处根相对链接作为已知历史例外记录于上表。本机绝对手册路径与外部网站不在仓库链接存在性检查范围内。限定范围的 `git diff --check` 通过。

本次为静态资料整理，没有进行 mock/回环、真实编译或真机验证，也没有更改设备状态。
