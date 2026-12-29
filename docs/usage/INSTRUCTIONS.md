# 调用节点与引脚编辑

本地编辑器可以在主程序和已绑定实例的功能块中识别调用。节点直接列出实参、嵌套调用和输出映射。选择一个端口就能修改对应的源码片段。修改后仍须编译，并用场景验证行为。

## 从梯形图新增调用

在[读写参数示例](EDIT.md#跟踪一个读写参数)中选择 `MAIN` 的网络 01，点击 **＋ 指令**，选择函数 `ADVANCE`。将 `DELTA` 填为 `2`，`COUNTN` 连接到 `SpareCount`，返回值填 `StepN`。弹窗预览应为 `STEPN := ADVANCE(2, SpareCount)`。应用后会在所选网络后插入一个独立网络，按声明顺序传参，更新 ST 和 PLCopen XML。此时灯将使用新插入的计算结果，可用“对比已保存版”查看影响，演示后撤销。

列表来自当前主程序可用的标量函数、可写功能块实例和[已声明的外部过程](VENDOR.md)。支持已实例化的定时器等标准块。需要新实例时请先在 ST 声明。输入必须接齐，输出映射可留空。双向引脚、结果和已连接的输出必须指向各自独立的同类型可写变量。不能选常量、工程输入、当前循环计数器或动态下标。带双向参数的函数须单独赋值。插入沿用当前分支和循环层次，选择不允许插入的位置时按钮不可用。

服务端会复查源码摘要、声明、绑定和相邻网络，再导出并读回 XML。检查不通过时保留原稿。插入只改浏览器草稿，不加载外部库，不访问控制器。可用 `python -m pytest src/plc_idf/tests/test_edit_calls.py` 检查插入与 XML 往返，在装有 MatIEC 时还会逐扫描核对重新导入的程序。

## 读懂节点

例如下面的片段中，第一条语句把 `TwicePlus` 的返回值写到 `Total`。第二条语句使用命名实参调用设备库中的指令，下例仅演示语法，未提供相应厂商库。

```iecst
Total := TwicePlus(Amount, 1);
Device.Send(Trigger := go, Value := Scale(Amount, 3), Done => q);
```

- `TwicePlus` 的位置参数按源码顺序标成 `#1`、`#2`。若源码前面有完整的标量 `FUNCTION` 声明，可同时看到形式参数名和声明类型。
- `Trigger := go` 把实参写在输入侧，`Done => q` 把输出映射到变量。`Value` 的实参又连接到 `Scale` 调用。修改 `Scale` 的第二个参数只替换 `3`。
- 普通赋值、比较、支持的功能块仍保留原网络。右侧表达式、块引脚或控制头里的函数调用会作为附加节点展示。修改 `IF`、`WHILE`、`UNTIL` 等条件中的参数会影响共享这个控制头的语句。
- 未知厂商调用只按源码能确定的形态绘制。位置参数不假设读写方向，命名实参不假设数据类型。调用次数、调用时的实参值、返回值和副作用均不能从图推断。端口上的变量名仅能关联已声明的标量或静态字段；动态下标不能靠扫描末值还原此前访问的元素。
- 同一功能块的不同实例共享一份实现。通过任一实例修改内部调用，重新构建后都会影响该定义的所有实例。
- 已确认标量签名的 `FUNCTION` 可切换到定义本身。函数名在函数体内是结果变量，输入参数只读。函数没有长期绑定的实例，同名主程序变量的扫描末值不会显示在函数局部变量上。

## 通过 Python 改动引脚

下面的例子在内存中把 `Offset` 从 1 改为 2，并打印更新后的语句。两个函数只读写传入的文本，不访问文件、运行程序或连接设备。

```python
from plc_idf.edit_units import analyze_unit, apply_unit_edit

source = """FUNCTION TwicePlus : INT
VAR_INPUT X: INT; Offset: INT; END_VAR
TwicePlus := X * 2 + Offset;
END_FUNCTION
PROGRAM MAIN
VAR Amount, Total: INT; END_VAR
Total := TwicePlus(Amount, 1);
END_PROGRAM"""
graph = analyze_unit(source)
draft = apply_unit_edit(source, {
    "op": "port",
    "network": 0,
    "call": 0,
    "port": 1,
    "value": "2",
    "source_sha256": graph["source_sha256"],
})
print(analyze_unit(draft)["networks"][0]["text"])
```

`analyze_unit(source, unit="")` 和 `apply_unit_edit(source, edit, unit="")` 以空字符串选择主程序。其他单元可使用功能块实例路径，或以 `@` 开头的函数定义标识。从 `graph["units"]` 中读取可选标识。每次修改使用同一单元和最新完整源码摘要。网络、调用和端口索引均从 0 开始。修改后重新分析，旧摘要或无效连接会触发 `ValueError`。

继续使用上面的源文本，在函数定义中把乘数改成 3。此操作修改所有调用点共用的计算公式。

```python
unit = "@TWICEPLUS"
function = analyze_unit(source, unit)
draft = apply_unit_edit(source, {
    "op": "rhs",
    "network": 0,
    "value": "X * 3 + Offset",
    "source_sha256": function["source_sha256"],
}, unit)
print(analyze_unit(draft, unit)["networks"][0]["text"])
```

函数选择支持 `MAIN` 之前声明、返回单个标量且局部变量和输入均为可确认标量的定义。`VAR_IN_OUT` 需要[可确认的调用绑定](PLCOPEN_INOUT.md)。可通过[工程声明文件](VENDOR.md)提供外部指令的类型和引脚顺序。重名或不明确的声明请保留在 ST 中。函数视图使用原始文件的行号和字符位置，`references` 中每行为空数组。

| 操作 | 附加字段 | 范围 |
| --- | --- | --- |
| `port` | `call`、`port`、`value` | 按实参位置替换一个表达式或输出映射 |
| `instruction_name` | `call`、`value` | 修改 `renamable` 为真的指令调用名，保留原实参 |
| `instruction_rhs` | `value` | 修改可核对类型的整个赋值右侧表达式 |
| `instruction_target` | `value` | 修改带有赋值左值的指令目标 |
| `island` | `value` | 对原本保留为 ST 的指令，整体修订完整语句并重新分析 |

每个操作还要传入 `network` 和 `source_sha256`。可读的调用位于 `network.calls`，没有调用的网络可省略该字段。节点的 `role` 区分整句调用、赋值右侧、块引脚和控制字段。`parent` 和 `depth` 表示调用之间的嵌套关系，`ports[].child` 表示单一直接输入调用，`children` 列出实参中的直接子调用。端口的 `direction` 取 `in`、`out`、`inout` 或 `arg`。`formal`、`type`、`result_type` 和 `variable` 仅在可确认时出现。字符位置 `start`、`end` 指向整份草稿，采用从 0 开始、右端不包含的 Unicode 字符区间，行号从 1 开始。

## 编辑边界与验证

不能确定完整调用范围的语句保留 ST。引脚内部含字符串或注释时保留原文，其他可独立定位的端口仍可修改。新端口值最长 2048 个字符，不接受注释、字符串、指令或附加语句。输出映射只能连接可写目标。新增表达式只接受可解析的操作数、标准函数和具有可确认标量签名的自定义函数。未知指令的兼容性仍需由目标环境验证。

图形索引和原生 JSON 仍使用保守的源模型。交互层 `analyze_unit` 将可识别的保留语句显示为 `instruction`。需要有类型调用的 LD 转换使用独立的 `TypedEditor`，按当前工程的声明和本次转换中的已知依赖检查输入和结果类型。未知指令不会凭空生成有类型的标准块。

运行 `python -m pytest src/plc_idf/tests/test_edit_instructions.py` 可检查调用边界、隐藏文本、未知端口、共享实例和签名隔离。装有本地 MatIEC 工具链时，测试还会编译已声明的函数和功能块，分别对原稿、修改调用点和实例定义的草稿、修改函数体的草稿回放三帧输入，比较主程序、分支判断和共享功能块的实际输出。厂商指令仅作静态编辑测试。
