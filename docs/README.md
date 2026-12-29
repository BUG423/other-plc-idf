# PLC-IDF 文档

PLC-IDF 是可供独立应用引用的公共开发框架。设备协议、业务控制策略和现场数据随各自的应用管理。

| 阅读顺序 | 文档 | 内容 |
| --- | --- | --- |
| 1 | [快速上手](../README.md#-快速上手) | 安装、创建项目、运行 ST 验收 |
| 2 | [架构与项目规范](architecture.md) | 目录布局、SDK 引用、项目清单、适配器接口 |
| 3 | [实时监视与回放](usage/WATCH.md) | 图形与源码联动、扫描值、采样契约和设备适配器 |
| 4 | [ST → 梯形图](usage/ST_TO_LADDER.md) | 布尔网络、数值运算、功能块与交换格式 |
| 5 | [双向编辑](usage/EDIT.md) | 图文同步、拖放、保存、草稿验证与重启本地实例 |
| 6 | [复合变量和执行轨迹](usage/TRACE.md) | 接口类型、已执行语句、容量和证据范围 |
| 7 | [梯形图 → ST](usage/LD_IMPORT.md) | PLCopen XML 导入与内存项目 |
| 8 | [编辑模型](usage/EDIT_MODEL.md) | 编辑范围和 Python API |
| 9 | [结构化梯形图](usage/STRUCTURED_LD.md) | 网络、分支、循环、跳转与 ST 重建 |
| 10 | [实例选择](usage/EDIT_UNITS.md) | 共享定义编辑和各实例独立状态 |
| 11 | [PLCopen 双向编辑](usage/PLCOPEN_FLOW.md) | 控制转移、XML 编辑、执行顺序与往返检查 |
| 12 | [指令和函数](usage/INSTRUCTIONS.md) | 图形引脚、嵌套调用与函数体 |
| 13 | [PLCopen XSD](usage/PLCOPEN_XSD.md) | 官方模式验证、变量声明与多程序单元 |
| 14 | [图形表达式](usage/WATCH_EXPRESSIONS.md) | 动态下标、类型和读值范围 |
| 15 | [外部库指令](usage/VENDOR.md) | 工程内签名、实例、过程与外部函数 |
| 16 | [读写参数和递归](usage/PLCOPEN_INOUT.md) | VAR_IN_OUT、递归图、尾调用和整数递推转换 |
| 17 | [跨网络跳转](usage/JUMPS.md) | 编辑标签、检查回边和同一扫描内的执行顺序 |
| 18 | [创建项目自有目标](usage/ADAPTER_INIT.md) | 从空目录创建独立设备工程，用同一份 ST 做本机模拟 |
| 19 | [部署与确认](usage/ADAPTER_WORKFLOW.md) | 完整应用身份、下装和启动回执、只读监视与未确认结果 |
| 20 | [协作规范](../AGENTS.md) | 业务边界、交付、设备状态与单文件记录规则 |

命令自带帮助，可从 `plcidf --help`、`plcidf dev --help`、`plcidf deploy --help`、`plcidf model inspect --help` 进入。公开示例位于 [examples/open_linux](../examples/open_linux)。

验证分为四层：静态契约检查、本地测试与回环、真实编译运行、目标设备验收。前一层通过不自动证明后一层成立。SLX 检查不执行模型；梯形图导出不证明设备能够编译或运行。
