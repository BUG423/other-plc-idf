# 通用示例

每个示例有独立目录，不含现场设备地址或厂商应用。

| 示例 | 用途 |
| --- | --- |
| [counter](open_linux/counter/) | 20 ms 扫描计数与心跳 ST 模板 |
| [motor](open_linux/motor/) | BOOL 输入、启动延时及需求场景验证 |
| [analog_hysteresis](open_linux/analog_hysteresis/) | REAL 输入、滞回与逐扫描验证 |
| [boolean_ladder](open_linux/boolean_ladder/) | BOOL ST 导出梯形图 SVG 和 PLCopen XML |

编译、部署和监控命令见[架构与项目规范](../docs/architecture.md)，梯形图的语法范围见[转换说明](../docs/usage/ST_TO_LADDER.md)。上述本地运行结果不代表物理 PLC 或硬实时验收。
