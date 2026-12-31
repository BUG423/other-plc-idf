# 用项目声明编辑外部指令

手里只有库函数的名称和引脚表时，可以先把调用接进梯形图。编辑器按项目声明显示引脚、方向和类型，并把修改同步到 ST、FBD 与 [PLCopen XML](PLCOPEN_FLOW.md)。库内部算法、设备地址和执行时间需要另行验证。

## 定义引脚

在应用项目的 `plcidf.json` 同级创建 `plcopen-vendor.json`。以下名称和接口均为虚构示例。实际声明按项目使用的库版本填写，随私有工程保管。导出的 XML 会包含指令名称、变量和连线，也应留在该项目内。

```json
{
  "schema": "plcidf.vendor.v1",
  "instructions": [
    {
      "name": "Demo.Scale",
      "kind": "function",
      "inputs": {"X": "INT", "Gain": "INT"},
      "input_order": ["X", "Gain"],
      "result": "INT",
      "aliases": ["ScaleLocal"]
    },
    {
      "name": "Demo.Latch",
      "kind": "functionBlock",
      "inputs": {"SetBit": "BOOL"},
      "outputs": {"Done": "BOOL"}
    },
    {
      "name": "Demo.Send",
      "kind": "procedure",
      "inputs": {"Start": "BOOL", "Count": "INT"},
      "inouts": {"Count": "INT"},
      "outputs": {"Ack": "BOOL"}
    }
  ]
}
```

| `kind` | 调用方式 | XML 中的表示 |
| --- | --- | --- |
| `function` | 表达式调用，`result` 指定标量返回类型 | `block` 的 `OUT` 引脚连接结果 |
| `functionBlock` | 先声明实例，再用实例名调用 | `block` 同时记录 `typeName` 和 `instanceName` |
| `procedure` | 直接按名称调用，作为一条语句 | 无实例名的 `block`，按声明连接输入和输出 |

`inputs` 列出所有按位置或 `:=` 传入的参数，含读写参数。`input_order` 可显式指定位置顺序，必须正好列出每个输入一次。省略时使用文件里 `inputs` 的键顺序。若工具会自动整理 JSON 键，建议写明顺序。`outputs` 只列出用 `=>` 接收的输出，适用于功能块和过程。函数的 `OUT` 留给返回值。

`inouts` 中的引脚必须已在 `inputs` 声明且类型相同。它们按 `VAR_IN_OUT` 处理，通过 `block/inOutVariables` 连接到调用方的同一个可写变量。禁止用常量、只读输入、动态下标、表达式或重复绑定代替。带读写参数的函数调用须独占赋值右侧，结果也不能覆盖该读写实参。

同一次调用中的多个写入目标必须彼此独立。假设 `Demo.Tick` 会读写传入的计数，`A[I] := Demo.Tick(I)` 会使目标下标受调用影响，`A[I] := Demo.Tick(A[0])` 在 `I = 0` 时会覆盖刚写入的元素。编辑器和 XML 转换都会拒绝这两种写法。若 `B` 是独立数组，`B[I] := Demo.Tick(A[0])` 可正常往返。多个 `=>` 也不能指向同一目标。

在图上改名时，已有声明的函数须改为可解析的调用，参数方向、数量及类型须匹配，返回值还须满足外层表达式。编辑嵌套调用后，外层功能块或过程的引脚会一起复核。

## 核对一次四向编辑

下面是对应的 `main.st` 交换样例。周期为 20 ms，未绑定物理 I/O。它只描述调用与条件，不提供 `Demo` 库的实现。

```iecst
(* X、Y 为无量纲 INT 计数，示例输入 0..10，初值 0。
   布尔量初始 FALSE，无 RETAIN。仅当 Ready 为真时传入可写的 Y。 *)
PROGRAM MAIN
VAR_INPUT X : INT; Run : BOOL; END_VAR
VAR_OUTPUT Y : INT; Ready : BOOL; Confirmed : BOOL; END_VAR
VAR Gate : Demo.Latch; END_VAR
Y := Demo.Scale(X, 2);
Gate(SetBit := Run, Done => Ready);
IF Ready THEN
    Demo.Send(Start := Run, Count := Y, Ack => Confirmed);
END_IF;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
```

1. 对已有有效项目运行 `plcidf -C /path/to/project edit`。编辑器和只读监视器自动读取项目根目录的声明文件。修改声明后重新打开编辑器，避免按旧接口改写草稿。
2. 在 ST 草稿里写入调用，确认 `Demo.Scale` 的两个参数分别对应 `X` 和 `Gain`。在图上把第二个参数从 `2` 改为 `3`，核对 ST 和 PLCopen XML 的输入连线。
3. 在 XML 视图把对应的 `<expression>3</expression>` 改为 `<expression>4</expression>`。解析成功后，核对 ST 中的 `DEMO.SCALE(X, 4)` 与图上参数。保存前，磁盘上的 ST 保持原样。
4. 切到 FBD，点击 `DEMO.SCALE` 的 `GAIN` 输入引脚，填入 `=5`。核对 ST、梯形图和 XML 中的新值，再决定是否保存。

也可在命令行单独交换文件。命令行需要显式传入声明文件，导入和导出都使用同一份声明。输出路径须为新路径。

```sh
project=/path/to/project
work=$(mktemp -d "$project/ld-check.XXXXXXXX")
catalog="$project/plcopen-vendor.json"
plcidf ladder export "$project/main.st" --plcopen --vendor "$catalog" \
  --output-dir "$work/ld" --json
plcidf ladder import "$work/ld/program.ld.xml" --vendor "$catalog" \
  --output "$work/roundtrip.st" --json
python -m plc_idf.fbd --flow --vendor "$catalog" "$project/main.st" "$work/program.fbd.xml"
plcidf ladder import "$work/program.fbd.xml" --vendor "$catalog" --output "$work/from-fbd.st" --json
```

`--vendor` 用于 PLCopen XML 与 ST 交换，不与 `--structured` 或 `--new-project` 混用。导出的 `ladder.json` 和两份命令行报告均含 `vendor_catalog_sha256`，可用来核对规范化签名、别名、引脚顺序与类型。新导出的 LD 和 FBD 还将摘要写入 TC6 文件头的 `contentDescription`。带标记的文件在导入时核对整个本地指令表，声明不匹配则拒绝。外部软件可能丢弃文件头信息，未携带该标记的文件仍按本地声明校验。这个摘要不标识库实现。XML 不携带库文件、实现代码或项目声明文件。接收方也需要匹配的原型与实际库，特别要核对引脚同名但含义不同的库版本。

## 可选参数和变长函数

只有库文档明确允许省略参数时才设置 `min_inputs`。例如 `inputs` 依次声明 `Value`、`Gain`、`Bias`，`min_inputs` 为 1，调用方可以只连 `Value`，也可以再连 `Gain` 或连齐三项。中间不能跳过，所有 `VAR_IN_OUT` 都必须在必填部分。无参诊断函数用 `"inputs": {}, "min_inputs": 0`，保留调用括号。

同类型重复引脚可用下面的声明。插入指令时可选输入会标出，空尾部由库按其自身规则处理。LD 和 FBD 只生成实际连接的引脚，转换器不补零或推断默认值。

```json
{
  "name": "Demo.Sum",
  "kind": "function",
  "inputs": {},
  "variadic": {"prefix": "Val", "type": "INT", "min": 2, "max": 5},
  "result": "INT"
}
```

将上述对象放到 `instructions` 数组中。`Demo.Sum(X, Y)` 使用 `VAL1` 和 `VAL2`，增加参数时依次使用 `VAL3` 至 `VAL5`。也可以在 `inputs` 指定一组固定前缀参数，`min` 和 `max` 只计后面的重复引脚。两种声明方式不能混用。调用名称、可用引脚、实参顺序和数量范围参与签名校验。图形插入也支持只有输出的过程与功能块，至少选一个可写目标。

## 读数与验证边界

`Demo.Send` 的 `Start`、`Count`、`Ack` 直接绑定 `Run`、`Y`、`Confirmed`。有对应采样时可查看这些变量的值。若 `Ready` 为假，调用被跳过，`Confirmed` 可能保留上次结果。一次扫描末值本身不能证明执行了该指令或设备确认了操作。无采样、没有可读映射或未观察到的内部状态保持未知。声明文件不会加载库、生成模拟读数或写入设备。

支持的标量为 `BOOL`、`SINT`、`USINT`、`INT`、`UINT`、`DINT`、`UDINT`、`BYTE`、`WORD`、`DWORD`、`REAL`、`LREAL` 和 `TIME`。每条指令最多 64 个输入和 64 个输出。函数默认要求全部输入。只有输出的过程和功能块使用空的 inputs 对象，例如 `{"name":"Drive.Status","kind":"procedure","inputs":{},"outputs":{"Ok":"BOOL"}}`。`aliases` 可列出最多 16 个等价调用名，XML 保留调用所用的名称，标识符按 IEC 惯例忽略大小写。支持点分名称，最多 8 段、总长 128 个字符，每段遵循 SDK 的 IEC 标识符规则。

声明文件限 256 KiB 的 UTF-8 普通文件，含别名最多 256 个名称。拒绝符号链接、重复字段、名称冲突和未知字段。同名异型重载、没有上限的变长参数、私有二进制指令、厂商专用语法和未知扩展没有通用转换规则。无法确定原型时，PLCopen 转换会报告错误。

运行 `python -m pytest src/plc_idf/tests/test_plcopen_vendor.py` 可验证声明、隔离、图端编辑及 XML 往返。安装本地 MatIEC 后，测试另行提供一个明确实现乘法的 ST 函数，比较别名调用在往返前后的连续扫描结果。该测试只覆盖这个替身。实际库执行、厂商 IDE 导入和真机状态仍需独立验收，报告保留 `vendor_execution_verified: false`。[官方 XSD 检查](PLCOPEN_XSD.md) 只验证 XML 结构。
