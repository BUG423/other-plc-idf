# ST 转梯形图

`plcidf ladder export` 把受支持的布尔 ST 转成离线梯形图，便于阅读、审查和工具交换。若要查看正在变化的接口值、定时器引脚或场景中的逐扫描状态，使用 `plcidf watch`。图形导出不访问设备、不改写源码，也不触发构建或下装。

## 快速导出

```bash
plcidf ladder export examples/open_linux/boolean_ladder/main.st \
  --output-dir /tmp/plcidf-ladder-example --json
```

输出目录须为现有父目录下的新路径。可直接打开 `program.ld.svg` 查看串并联触点、常开与常闭触点和线圈。另两个文件供程序读取。

- `program.ld.xml` 使用 PLCopen TC6 2.01 命名空间，记录程序变量、初值、触点、线圈、位置和连接关系。
- `ladder.json` 记录程序名、源码文本的 SHA-256、变量和每条网络的通路。一个通路内的触点串联，多条通路并联。`[]` 表示永不导通，`[[]]` 表示无条件导通。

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
- 本地检查包括变量、连接、ID、无环、线圈存储方式及显式执行顺序。**尚未验收官方完整 XSD、厂商编辑器导入、编译或真机行为**。在外部编辑器中须单独核对扫描顺序、变量保持属性、任务、I/O 映射和目标平台行为。
- 复杂数值算法和计时器等功能块保留在 ST 中。监视视图可以显示已采样的接口值，离线 XML 导出仍限于上表范围。

## 官方依据

[PLCopen FAQ](https://www.plcopen.org/standards/logic/iec-61131-3/faqs/) 明确指出，并不存在任意 IEC 语言之间都能转换的普遍承诺；限制子集才可能获得有限可移植性。[IEC 61131-10 官方介绍](https://www.plcopen.org/standards/logic/iec-61131-10/) 定义包含 ST、LD 等语言的 XML 交换格式，并不意味着每个消费工具都支持所有元素。

[CODESYS 的 LD/FBD 说明](https://content.helpme-codesys.com/en/CODESYS%20LD%20FBD/_ldfbd_start_page.html) 将触点/线圈式 LD 和功能块语言的能力分开说明；其 [ST Block](https://content.helpme-codesys.com/en/CODESYS%20Ladder/_ld_cmd_insert_structuredtextblock.html) 是在梯形图中包含 ST 的具体厂商功能，不能外推成所有 PLC 的兼容保证。本 SDK 不复制或附带需额外许可的标准 XSD。
