# 从 PLCopen 梯形图导入 ST

`plcidf ladder import` 读取 PLCopen TC6 2.0 或 2.01 XML 的变量声明、连线和执行顺序，生成可编辑的 ST 文件或本地内存项目。可读取其他工具生成的受支持网络，无需 SDK 专有元数据或原始 ST。导入过程不编译、不连接设备、不修改原文件。

## 试用

在仓库根目录运行以下命令。示例先用 SDK 生成一份独立的 XML。有现成文件时，可直接把导入命令中的 XML 路径换成自己的文件。

```bash
demo="$(mktemp -d)"
plcidf ladder export examples/open_linux/boolean_ladder/main.st --output-dir "$demo/ld"
plcidf ladder import "$demo/ld/program.ld.xml" --output "$demo/converted.st" --json
plcidf ladder import "$demo/ld/program.ld.xml" --new-project "$demo/local" --json
plcidf -C "$demo/local" check --json
```

`--output` 写入新的 `.st` 文件，保留程序名、变量名、变量作用域和已有任务。指定 `--program-name` 可显式替换程序名及其实例绑定。`--new-project` 创建新的 `open-linux` 项目，按本地契约使用 `MAIN`。不会覆盖已有目标。检查通过仅说明工程契约成立。

- XML 缺少任务时，生成 `Config0 / Res0 / scan / instance0`，优先级为 0，默认周期 20 ms。可用 `--cycle-ms` 指定 1 至 1000 ms。SDK 的 [ST 导出](ST_TO_LADDER.md) 仅导出程序体，原周期可在同目录 `ladder.json` 的 `source_cycle_ms` 中查阅。
- 已有任务必须是单配置、单资源、单周期任务、单程序实例，且绑定正确。周期须为整毫秒的 IEC 常量，例如 `T#50ms` 或 `T#0.05s`。显式指定的周期与 XML 冲突时拒绝导入。
- `--new-project` 或显式 `--program-name MAIN` 使用本地标准任务名称和优先级 0，保留原周期。报告的 `original_name` 和 `original_task` 记录导入前信息，`task_defaulted` 表示原文件缺少任务，`task_adapted` 表示已有任务的名称或优先级经过适配。
- 本地项目把 `inputVars` 和 `outputVars` 作为内存信号。没有地址的 `localVars` 仍保留为内部变量。创建项目还需满足本地信号数量和类型限制。

## 将带地址的布尔点转为内存信号

导入默认拒绝带地址的变量。要离线演示这类梯形图，可显式使用 `--map-io`。下例生成的 ST 只读写本地逻辑变量，无法操作原来的物理端子。

```bash
plcidf ladder import plc.xml --map-io --output converted.st --json
```

此选项仅接受 BOOL 输入位（如 `%I0.0`、`%IX0.0`）和输出位（如 `%Q0.0`、`%QX0.0`）。字节号为一至五位十进制数，范围 0 至 65535，位号为 0 至 7。这是离线转换范围，无法证明具体设备存在对应地址。部分工具把这些位声明在 `localVars` 中，导入时按照 I、Q 分别转为 `VAR_INPUT`、`VAR_OUTPUT`。保留变量名，报告中的 `memory_mappings` 按变量名列出原始地址。ST 中不生成 `AT` 绑定。

地址别名会导致独立内存变量失去原来的共享关系，因此一律拒绝。例如 `%I01.0` 和 `%ix1.0` 视为同一位。地址方向与声明冲突、网络写入输入位、字地址、内部存储区地址及通配地址也会被拒绝。

离线抽查使用 [andisama 的 OpenPLC Editor 项目](https://github.com/andisama/Hello-World-with-Open-PLC-Editor) 中的 [固定版本 plc.xml](https://raw.githubusercontent.com/andisama/Hello-World-with-Open-PLC-Editor/c5c780c5096c51c73cb170e1ec82e46cbfc42a23/plc.xml)，原始文件 SHA-256 为 `3602ce7ba8d7350a88c2f63524fc7c8d03083348f6900ccd18c124cc2c85812e`。未经修改的 XML 默认被拒绝，指定 `parse_ld(xml, map_io=True)` 后解析得到两路 BOOL 输入、一路 BOOL 输出、三个原地址、一条自锁网络与 20 ms 周期。仅解析了该文件，没有执行、编译或随 SDK 分发第三方程序。此样例只覆盖该文件采用的 TC6 结构。

## 语义与边界

| 元素 | 导入行为 |
| --- | --- |
| 声明 | 单个 program POU，支持输入、输出及局部变量。标量类型包括 BOOL、INT、DINT、UINT、UDINT、REAL 和 TIME。支持简单字面量初值 |
| 常开、常闭、串并联 | 按 `localId` 和 `refLocalId` 还原图。触点与上游串联，多根输入线按 OR 合并。共享线及跨写入点的中间结果会生成独立局部变量，避免重复读取已改变的值 |
| 普通和反相线圈 | 每次扫描赋值，反相线圈将通路结果取反 |
| 置位和复位 | 生成条件赋值。断开时保留原值，同一扫描多次写入按网络顺序生效。自锁通过读取线圈变量表达 |
| 上升沿、下降沿 | 每个边沿触点或线圈生成独立的 `R_TRIG` 或 `F_TRIG` 实例。触点检测操作数，线圈检测上游通路，首次扫描行为以 MatIEC 实例初值为准 |
| 功能块与数据线 | 支持声明过的局部 `R_TRIG`、`F_TRIG`、`TON`、`TOF`、`TP`、`CTU`、`CTD`、`CTUD`、`SR`、`RS`。每个实例调用一次，输入须全部连接，多个输出用 `formalParameter` 选定。支持 `inVariable` 的单变量或常量及 `outVariable` 的标量赋值 |

**网络顺序影响控制结果。** 优先使用明确的 `executionOrderId`。有序号时须完整覆盖运算节点或全部赋值节点，不得重复或与依赖矛盾。全为 0 视为未指定。缺少序号时，纯线圈网络按右母线连接顺序执行。没有右母线或混合数据输出时使用输出节点的 XML 顺序。导入器不按坐标猜测执行顺序。若原工具采用其他约定，应先核对多次写入、跨网络读取及首次扫描结果。

下列内容会被拒绝，包括多 POU、未显式转换的物理地址、保持声明、数组或自定义类型、触发任务、无法识别的功能块或引脚、组合边沿与存储修饰、断线、歧义连接和循环连线。只忽略标记为可丢弃的厂商附加数据。XML 中的 DTD 和实体声明被拒绝，表达式不会直接作为任意 ST 执行。CLI 输入上限为 4 MiB，图和生成源码另有规模限制。

## 验证

```bash
python -m pytest src/plc_idf/tests/test_ladder_import.py
```

测试独立构造 TC6 图，覆盖串并联、自锁、反序节点、执行顺序、初值、任务及错误输入。已安装固定版本 MatIEC 时，还会编译导入后的 ST，跨扫描验证置位复位、自锁、TON 和上升沿。这些检查不包含正式 XSD 全量验证、厂商软件导入、实物 I/O 或真机验收。

可参考 [PLCopen XML 格式与示例](https://www.plcopen.org/download_file/force/df0925d6-8953-4d87-a12d-f603ad25ddc6/342/) 和 [TC6 2.01 图元定义](https://plcopen.org/system/files/downloads/tc6_xml_v201_xsd.pdf#page=184)。执行顺序回退和标准任务适配是本导入器的约定。
