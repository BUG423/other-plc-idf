# 从 PLCopen 梯形图导入 ST

`plcidf ladder import` 读取 PLCopen TC6 2.0 或 2.01 XML 的变量声明、连线和执行顺序，生成可编辑的 ST 文件或本地内存项目。可读取其他工具生成的受支持网络，无需 SDK 专有元数据或原始 ST。导入过程不编译、不连接设备、不修改原文件。

带外部调用的 XML 需要 [`--vendor` 工程签名](VENDOR.md)。[跨网络跳转](JUMPS.md)、[读写参数与递归函数](PLCOPEN_INOUT.md) 使用有序图导入。默认保留显式跳转与递归调用。`--portable` 可将主程序跳转和受支持的尾递归转换为本机循环，保留在同一扫描内执行。

若文件是 PLC-IDF 导出的 `.ld.json`，用 `plcidf ladder import program.ld.json --output restored.st` 重建 ST。它使用[结构化图格式](STRUCTURED_LD.md)，保留原声明和任务，不接受 XML 专用的改名、任务适配、地址映射或新建项目选项。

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

- XML 缺少任务时，生成 `Config0 / Res0 / scan / instance0`，优先级为 0，默认周期 20 ms。可用 `--cycle-ms` 指定 1 至 1000 ms。SDK 的[布尔模式导出](ST_TO_LADDER.md)仅导出程序体，原周期可在同目录 `ladder.json` 的 `source_cycle_ms` 中查阅。`--typed` 和 `--plcopen` 可在 XML 中保留原任务。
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

## 控制流与多程序单元

含跳转、标签、返回、数组、命名数据类型或多个程序单元时，自动使用[有序 LD 读取规则](PLCOPEN_FLOW.md)。可重建循环、分支、提前退出、独立函数和功能块定义，支持的保持属性和初值见[类型声明](PLCOPEN_XSD.md)。以下各表描述无控制转移的标量网络。

## 标量网络的语义与边界

| 元素 | 导入行为 |
| --- | --- |
| 声明 | 单个 program POU，支持输入、输出及局部变量。标量类型包括 BOOL、INT、DINT、UINT、UDINT、REAL 和 TIME。支持简单字面量初值 |
| 常开、常闭、串并联 | 按 `localId` 和 `refLocalId` 还原图。触点与上游串联，多根输入线按 OR 合并。共享线及跨写入点的中间结果会生成独立局部变量，避免重复读取已改变的值 |
| 普通和反相线圈 | 每次扫描赋值，反相线圈将通路结果取反 |
| 置位和复位 | 生成条件赋值。断开时保留原值，同一扫描多次写入按网络顺序生效。自锁通过读取线圈变量表达 |
| 上升沿、下降沿 | 每个边沿触点或线圈生成独立的 `R_TRIG` 或 `F_TRIG` 实例。触点检测操作数，线圈检测上游通路，首次扫描行为以 MatIEC 实例初值为准 |
| 连接器 | 一个 `connector` 可由一个或多个同名 `continuation` 引用。名称按 IEC 标识符规则忽略大小写。遇到重名源、未定义连接器、悬空端点或循环时拒绝导入 |
| 数据线 | `inVariable` 读取已声明的单个标量或基本字面量，`outVariable` 写入局部变量或输出变量。并联线只允许合并 BOOL。无状态函数的输出可以接另一函数、功能块引脚、线圈或标量输出 |
| 功能块 | 支持声明过的局部 `R_TRIG`、`F_TRIG`、`TON`、`TOF`、`TP`、`CTU`、`CTD`、`CTUD`、`SR`、`RS`。计数器还支持 `_DINT` 和 `_UDINT` 版本。可读入与本地 MatIEC 签名一致的 `HYSTERESIS`、`SEMA`、`RAMP`、`INTEGRAL`、`DERIVATIVE` 和 `PID`。每个实例只调用一次，输入须全部连接。同一输出可被多次引用，多个输出用 `formalParameter` 选定 |

**网络顺序影响控制结果。** 优先使用明确的 `executionOrderId`。有序号时须完整覆盖全部赋值节点、全部赋值与块节点，或全部运算节点（命名连接器可整体省略序号）。序号不得重复或与依赖矛盾。全为 0 视为未指定。缺少序号时，纯线圈网络按右母线连接顺序执行。没有右母线或混合数据输出时使用输出节点的 XML 顺序。未单独指定顺序的上游节点在首次引用前求值。导入器不按坐标猜测执行顺序。若原工具采用其他约定，应先核对多次写入、跨网络读取及首次扫描结果。

普通标量网络拒绝未显式转换的物理地址、保持声明、触发任务、无法识别的功能块或引脚、组合边沿与存储修饰、断线、歧义连接和循环连线。只忽略标记为可丢弃的厂商附加数据。XML 中的 DTD 和实体声明被拒绝，表达式不会直接作为任意 ST 执行。CLI 输入上限为 4 MiB，图和生成源码另有规模限制。

## 无状态函数与类型

导入器和 `ladder export --typed` 共用 [函数签名](../../src/plc_idf/ld_functions.py)。数值类型包括 `INT`、`DINT`、`UINT`、`UDINT`、`REAL`。表中的同类型要求针对数据输入，选择引脚单独校验。

| 指令 | 输入引脚 | 类型和结果 |
| --- | --- | --- |
| `ADD MUL MIN MAX` | `IN1` 至 `INn`，2 至 32 路 | 同类型数值，结果同型 |
| `SUB DIV MOD` | `IN1 IN2` | 同类型数值，`MOD` 只接受整数 |
| `ABS`、`LIMIT` | `IN` 或 `MN IN MX` | 取绝对值或限制上下界，结果与数值输入同型 |
| `GT GE LT LE EQ NE` | `IN1 IN2` | 比较同类型数值或 TIME，返回 BOOL。`EQ NE` 也可比较 BOOL |
| `AND OR XOR`、`NOT` | 2 至 32 路 `IN1` 至 `INn` 或单路 `IN` | 仅 BOOL 逻辑运算 |
| `MOVE SEL MUX` | `IN`、`G IN0 IN1` 或 `K IN0 …` | 支持同类型数值、BOOL、TIME。`G` 为假选 IN0，为真选 IN1。`K` 是从 0 开始的整数索引，数据输入允许 2 至 32 路 |
| `SQRT LN LOG EXP SIN COS TAN ASIN ACOS ATAN`、`EXPT` | `IN` 或 `IN1 IN2` | REAL 输入和结果，三角函数使用弧度 |
| `源类型_TO_目标类型` | `IN` | 上述五种数值类型之间的显式转换，例如 `INT_TO_REAL`。转换行为由 MatIEC 决定 |

函数用 `block` 的 `typeName` 标识，没有实例名。按 `formalParameter` 匹配输入，无需依赖 XML 中的排列。单输入函数也可使用 `IN1` 或空引脚名。单一结果允许 `OUT` 或空名。每个函数生成一个带类型的局部变量，供后续引脚复用。显式 `EN`、`ENO`、双向参数、位串运算和隐式数值升宽不在此范围内。

例如 `ADD(5, 6)` 的输出接到 UINT 变量，导入器会沿线推断并生成 `ADD(UINT#5, UINT#6)`。比较两个无类型整数常量时，输出只能确定为 BOOL，无法决定输入的位宽，需为至少一个输入提供 `INT#5` 这类明确类型。类型冲突、超出范围或未消除的歧义都会终止转换。

本地 `open-linux` 运行时按固定版本 MatIEC 的 `lib/C/iec_std_lib.h` 绑定主机数学库，包括 REAL 转整数所需的 `fmod`。更新后构建的运行程序哈希会变化，历史产物仍按各自的清单核验。重建后才能使用新增入口。离线导入不校验运行中除数、索引及函数定义域，也不模拟厂商的溢出处理、故障标志或 PID 参数语义。迁移时需用原项目边界值单独核对。

## 验证

```bash
python -m pytest src/plc_idf/tests/test_ladder_import.py
```

测试独立构造 TC6 图，覆盖串并联、自锁、反序节点、执行顺序、初值、任务及错误输入。已安装固定版本 MatIEC 时，还会编译导入后的 ST，跨扫描验证置位复位、自锁、TON、上升沿、命名连接器保留写入前的值，以及同一扫描读回刚写入的结果。函数测试在四次扫描中逐项比较表中各指令的代表性输入与输出。扩展块测试覆盖宽位计数器、滞回、信号量、斜坡、积分、微分和 PID 手动模式。这些检查不包含所有重载组合、正式 XSD 全量验证、厂商软件导入、实物 I/O 或真机验收。

可参考 [PLCopen XML 格式与示例](https://www.plcopen.org/download_file/force/df0925d6-8953-4d87-a12d-f603ad25ddc6/342/) 和 [TC6 2.01 图元定义](https://plcopen.org/system/files/downloads/tc6_xml_v201_xsd.pdf#page=184)。执行顺序回退和标准任务适配是本导入器的约定。
