# ST 转梯形图

`plcidf ladder export` 把受支持的 ST 转成离线梯形图，便于阅读、审查和工具交换。若要查看正在变化的接口值、定时器引脚或场景中的逐扫描状态，使用 `plcidf watch`。图形导出不访问设备、不改写源码，也不触发构建或下装。

## 快速导出

```bash
plcidf ladder export examples/open_linux/boolean_ladder/main.st \
  --output-dir /tmp/plcidf-ladder-example --json
```

输出目录须为现有父目录下的新路径。可直接打开 `program.ld.svg` 查看串并联触点、常开与常闭触点和线圈。另两个文件供程序读取。

- `program.ld.xml` 使用 PLCopen TC6 2.01 命名空间，记录程序变量、初值、触点、线圈、位置和连接关系。
- `ladder.json` 记录程序名、源码文本的 SHA-256、变量和每条网络的通路。一个通路内的触点串联，多条通路并联。`[]` 表示永不导通，`[[]]` 表示无条件导通。

## 交换嵌套控制结构与动态循环

使用 `plcidf ladder export examples/open_linux/structured/main.st --plcopen --output-dir /tmp/structured_ld` 可以直接生成标准 XML、SVG 和图形摘要。回导时读取实际连接和控制转移，参见[PLCopen 交换与图文联动](PLCOPEN_FLOW.md)。兼容格式 `--typed` 的限制只适用于该选项。

### 保留原始排版与注释

```bash
demo="$(mktemp -d)"
plcidf ladder export examples/open_linux/structured/main.st --structured --output-dir "$demo/ld" --json
plcidf ladder import "$demo/ld/program.ld.json" --output "$demo/restored.st" --json
cmp examples/open_linux/structured/main.st "$demo/restored.st"
```

`--structured` 只生成一个 [PLC-IDF 结构化 LD 文件](STRUCTURED_LD.md)。它把网络、控制字段和顺序分别记录，保留嵌套循环及跳转。CLI 读入时去除可选的 UTF-8 BOM，并将换行规范为 LF。导出会检查重建的 ST 文本是否与规范化后的原文一致。要查看图形和逐扫描核对输入输出，使用[双向编辑器](EDIT.md)。

## 带数据类型、标准块和任务的交换

```bash
demo="$(mktemp -d)"
plcidf ladder export examples/open_linux/motor/main.st --typed --output-dir "$demo/ld" --json
plcidf ladder import "$demo/ld/program.ld.xml" --output "$demo/back.st" --json
```

`--typed` 读一个完整 PROGRAM，输出独立 XML、连线示意 SVG 和 `plcidf.ladder.typed.v1` 清单。涉及任务时保留周期、优先级、程序实例和绑定。导出前自动按 [LD 导入约定](LD_IMPORT.md) 重新解析 XML，检查类型、依赖和执行顺序。该检查不执行代码。默认模式使用下文的布尔转换器。`--extended`、`--typed`、`--structured` 和 `--plcopen` 互斥。

- 支持 BOOL、INT、DINT、UINT、UDINT、REAL、TIME 的 VAR、VAR_INPUT、VAR_OUTPUT、单值初值、常闭触点、线圈和置位复位。仅给 ST 文件时，VAR 保持为内部变量。编辑器导出还使用本地清单所声明的输入输出方向。
- 支持导入器列出的标准函数和功能块，使用有序的真实数据连线。实例需要在读取其输出前无条件调用一次，显式列出所有输入，至少一个输出有消费者。支持输出映射。数值类型转换要显式写出。中缀除法和 MOD 限制为非零整数字面量除数。
- 嵌套 IF / ELSIF / ELSE 使用内部 BOOL 保存分支条件，整数 CASE 在入口捕获一次选择值，支持枚举和闭区间。前面语句修改原始条件不会使后续分支额外执行。条件赋常量可转为 S/R，其他受支持赋值可用 SEL 选择旧值或新值。这只保持普通内存扫描结果，不保证写入次数。会引入未选分支运算风险的表达式拒绝导出。
- 支持顶层、正步长、常数边界的 FOR，展开 1 至 32 次迭代，保留最终递增后的索引。拒绝修改循环变量、越界、嵌套循环和循环内状态块调用。动态循环、提前退出、结构体、数组、用户块等可使用 [`--plcopen`](PLCOPEN_FLOW.md)，不将无法独立交换的 ST 藏入 XML。
- 导入后可能增加保存中间值的局部变量。带溢出、舍入、非有限值、函数定义域或不同运行时语义的程序需另外验证。导出不会替换项目源码或执行设备动作。离线编译回放检查见 `src/plc_idf/tests/test_typed_ladder.py`。

## 默认与扩展模式

| ST 逻辑 | 默认导出 | 加 `--extended` |
| --- | --- | --- |
| `BOOL` 赋值、`AND`、`OR`、`NOT`、括号、`TRUE/FALSE` | 支持 | 支持 |
| `XOR`、布尔比较 `=` 和 `<>`、`AND` 的别名 `&` | 拒绝 | 以串并联触点表示 |
| 线圈自锁、级联读取、多次写同一线圈 | 拒绝 | 保留程序书写顺序 |
| 非嵌套 `IF`、`ELSIF`、`ELSE`，每个分支含一条或多条布尔赋值 | 拒绝 | 生成置位、复位或带保持支路的普通线圈 |
| SDK 标准 `open-linux` 单任务配置 | 拒绝 | 识别周期，仅导出程序体 |
| 其他控制流、数值运算与比较、数组、功能块调用及 `RETAIN` | 拒绝 | 拒绝 |

可输入一段赋值语句或单个 `PROGRAM`。变量名不区分大小写。未提供声明时，赋值目标推断为输出，其余变量推断为输入。提供 `VAR`、`VAR_INPUT` 或 `VAR_OUTPUT` 声明后，所有变量均须声明为 `BOOL`，且不能写入 `VAR_INPUT`。扩展模式的表达式优先级由高到低为 `NOT`、`= / <>`、`AND / &`、`XOR`、`OR`。

### 停机优先的置位与复位示例

可直接在临时目录试用以下离线示例。它没有物理 I/O 映射。

```bash
demo="$(mktemp -d)"
cat > "$demo/main.st" <<'ST'
PROGRAM Control
VAR_INPUT
    Start, Stop : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Running, Lamp : BOOL := FALSE;
END_VAR

(* Offline BOOL example. No task or I/O binding, no RETAIN. Stop wins. With both inputs low, Running keeps its prior scan value.
   With Start held high, releasing Stop sets Running on the next scan. *)
IF Stop THEN
    Running := FALSE;
ELSIF Start THEN
    Running := TRUE;
END_IF;
Lamp := Running;
END_PROGRAM
ST
plcidf ladder export "$demo/main.st" --extended --output-dir "$demo/ld" --json
```

这里的三条网络依次执行。

1. `Stop` 导通时，复位线圈 **R** 将 `Running` 清零。
2. 只有 `NOT Stop AND Start` 导通时，置位线圈 **S** 才将 `Running` 置为真。前两条网络都不导通时，`Running` 保持该次写入前的值。
3. 普通线圈 `Lamp` 在同一扫描内读取更新后的 `Running`，每次都赋值。

`IF/ELSIF/ELSE` 只执行第一个匹配分支。导出时，后续分支串入先前条件的反相逻辑。同一分支中多条赋值按书写顺序执行。若整个条件结构中除最后一条以外的任一赋值会改写条件链读取的变量，工具拒绝转换，以免重复读取的条件改变。分开的多条独立 `IF` 则依次生效，同一扫描中最后一次实际写入决定最终值。

条件分支中，`TRUE` 和 `FALSE` 字面量赋值分别生成置位和复位线圈。其他布尔表达式生成带保持支路的普通线圈。例如 `IF Enable THEN Q := A; END_IF;` 的通路为 `(Enable AND A) OR (NOT Enable AND Q)`，使 `Enable` 为假时保留原值。这只描述扫描中的布尔变量值，不能据此认定设备执行了某次写入。

`--extended` 使用 `plcidf.ladder.boolean.v2` 模型，网络中 `order` 从 1 开始，`storage` 取 `none`、`set` 或 `reset`。XML 中触点和线圈的 `executionOrderId` 递增。字段来自 [PLCopen TC6 XML 2.01 的 LD 对象说明](https://plcopen.org/system/files/downloads/tc6_xml_v201_xsd.pdf#page=184)。默认模式保持原有的 v1 JSON 结构。

若完整源码采用 [open-linux 的单任务布局](../architecture.md#本地项目的构建与运行)，扩展模式只接受 `MAIN / Config0 / Res0 / scan / instance0`，周期为 `T#1ms` 到 `T#1000ms` 且优先级为 0。JSON 中的 `source_cycle_ms` 记录识别出的周期，未提供配置时为 `null`。导出物不包含可执行任务调度，`task_exported` 恒为 `false`。

## 逐扫描验证

Python 接口每次调用 `evaluate_program` 计算一次扫描，返回本次程序所有赋值目标的最终值，包括内部线圈。未传入的变量取声明初值，默认 `FALSE`。跨扫描状态由调用方显式传递。

```python
from plc_idf.ladder import evaluate_program, parse_boolean_st

program = parse_boolean_st("Run := (Start OR Run) AND NOT Stop;", extended=True)
state = {}
for start, stop in [(True, False), (False, False), (True, True)]:
    state = evaluate_program(program, {**state, "Start": start, "Stop": stop})
    print(state["Run"])  # True, True, False
```

```bash
python -m pytest src/plc_idf/tests/test_ladder.py src/plc_idf/tests/test_ladder_extended.py
```

测试覆盖布尔真值表、跨扫描顺序、分支优先级、损坏的 XML 连接和禁止覆盖。安装 MatIEC 后，测试还会用相同的输入序列逐扫描比对真实 ST 本地运行结果与独立的 XML 连接图求值结果。

## 验证边界

- 单个程序最多 128 条网络，每条网络最多 256 条并联通路，每条通路最多 128 个触点。另有源码、嵌套深度、条件展开以及全程序通路和触点总量限制。超限或遇到不支持的语义时，在创建输出目录前报错。
- 本地检查包括变量、连接、ID、无环、线圈存储方式及显式执行顺序。可独立使用[官方 2.01 XSD](PLCOPEN_XSD.md)检查示例。厂商编辑器导入、编译和真机行为尚未验收。在外部编辑器中须单独核对扫描顺序、变量保持属性、任务、I/O 映射和目标平台行为。
- 布尔模式仅限上表范围。数值算法和计时器可使用上文的 `--typed`，无法独立交换的控制结构继续保留在工程 ST 中。

## 官方依据

[PLCopen FAQ](https://www.plcopen.org/standards/logic/iec-61131-3/faqs/) 明确指出，并不存在任意 IEC 语言之间都能转换的普遍承诺；限制子集才可能获得有限可移植性。[IEC 61131-10 官方介绍](https://www.plcopen.org/standards/logic/iec-61131-10/) 定义包含 ST、LD 等语言的 XML 交换格式，并不意味着每个消费工具都支持所有元素。

[CODESYS 的 LD/FBD 说明](https://content.helpme-codesys.com/en/CODESYS%20LD%20FBD/_ldfbd_start_page.html) 将触点/线圈式 LD 和功能块语言的能力分开说明；其 [ST Block](https://content.helpme-codesys.com/en/CODESYS%20Ladder/_ld_cmd_insert_structuredtextblock.html) 是在梯形图中包含 ST 的具体厂商功能，不能外推成所有 PLC 的兼容保证。本 SDK 不复制或附带需额外许可的标准 XSD。

## 从 ST 导出和回读 FBD 功能块图

FBD 用运算块和引脚连线表示数据流，LD 用触点和线圈表示网络。两种导出共用布尔表达式树。以下命令在仓库根目录、已安装开发环境下运行，输出路径必须尚不存在。

```bash
python -m plc_idf.fbd examples/open_linux/boolean_ladder/main.st program.fbd.xml
```

默认模式支持无反馈的 BOOL 赋值、常量和 AND、OR、NOT。带分支、循环、数组和多个程序单元的项目请使用有序网络模式。

```bash
python -m plc_idf.fbd --flow examples/open_linux/structured/main.st structured.fbd.xml
plcidf ladder import structured.fbd.xml --output returned.st
plcidf ladder export returned.st --plcopen --output-dir returned-ld
```

有序模式在导出时比较 LD 与 FBD 回读得到的 ST。仅在两者一致时交付 FBD。示例通过本地 TC6 2.01 XSD 校验。图形转换的输入范围和在线值来源见[四视图编辑](PLCOPEN_FLOW.md)。未验证厂商软件导入。
