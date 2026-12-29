# PLCopen LD 读写参数与递归函数

在 `--plcopen` 模式下，图形编辑器和离线转换器按已声明的形参类型识别 `FUNCTION` 与 `FUNCTION_BLOCK`。普通输入传入值，`VAR_IN_OUT` 使用一个可写变量接收调用后的结果。递归函数可做静态交换，符合条件的尾递归和单参数整数递推还可以用 `--portable` 生成面向本地 MatIEC 的循环版本。

## 读写引脚

下面是[本地回归程序](../../src/plc_idf/tests/test_plcopen_inout.py)的核心调用。程序周期 20 ms，所有接口都是无量纲 `INT` 计数值，初值为零，不保持。输入序列仅用于内存回放。

```iecst
FUNCTION Advance : INT
VAR_INPUT Delta : INT; END_VAR
VAR_IN_OUT Acc, Seen : INT; END_VAR
Acc := Acc + Delta;
Seen := Seen + 1;
Advance := Acc;
END_FUNCTION

FUNCTION_BLOCK Doubler
VAR_IN_OUT Value : INT; END_VAR
VAR_OUTPUT After : INT; END_VAR
Value := Value * 2;
After := Value;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR_INPUT Amount : INT; END_VAR
VAR_OUTPUT Total, Running, Visits, Snapshot : INT; END_VAR
VAR Worker : Doubler; END_VAR
Total := Advance(Amount, Running, Visits);
Worker(Value := Running, After => Snapshot);
END_PROGRAM
```

`Advance` 先把输入加到 `Running`，再更新 `Visits`，返回的 `Total` 保存了加法完成时的结果。随后 `Worker` 将同一个 `Running` 翻倍。调用结束时，`Running` 与 `Snapshot` 相同。通过这两个不同写入点，可以检查重新导入的图是否保留了扫描内顺序。

| 扫描 | Amount | Total | Running | Visits | Snapshot |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2 | 2 | 4 | 1 | 4 |
| 2 | -1 | 3 | 6 | 2 | 6 |
| 3 | 0 | 6 | 12 | 3 | 12 |
| 4 | 3 | 15 | 30 | 4 | 30 |
| 5 | -2 | 28 | 56 | 5 | 56 |

PLCopen 声明使用 `interface/inOutVars`，调用使用 `block/inOutVariables`。SDK 输出 `inOutVariable` 标记实际变量，导入也接受直接指向同类型可写变量的 `inVariable`。接点只提供逻辑通断，不能替代变量引用。

- 读写参数支持已声明的标量、可写结构体标量成员及静态下标的标量元素。每个形参都要连接。拒绝初值、保持限定符、只读输入、常量、动态下标和计算表达式。
- 同一调用中各读写引脚须绑定不同变量。禁止将同一变量再用作本次函数结果或功能块输出目标。不同调用可以先后使用同一变量。
- 带读写参数的函数用作独立赋值右侧。条件、复合表达式或嵌套调用可能改变求值次数，转换器会拒绝此类形式。功能块允许只有读写参数而没有普通输入。
- 编辑器对主程序中具有可确认调用绑定的可变单元开放主体编辑。函数参数与局部变量属于一次调用，不能借用主程序里同名变量的扫描末值。

## 递归的静态检查

函数声明会先登记名称、输入顺序、读写子集和返回类型。自递归和互递归使用带形参的标准 LD 功能块图元，无需展开调用。回读时检查各调用点和实际跳转图。递归组内的每个函数都要有一条避开组内调用、写入本函数结果并能退出的控制路径。组外的前向函数调用、递归功能块实例和递归类型都会被拒绝。

`recursive_functions` 保存被识别的递归函数名。存在一条静态路径无法证明运行时一定命中、栈空间足够或任务能在一个周期内结束。用 SDK 固定工具链的默认 `iec2c` 命令检查自递归 `Down` 和互递归 `AnyEven`、`AnyOdd` 时，两组原文和两组直接回读的 ST 均未通过编译。原始递归图只用于静态检查。

## 可选的循环转换

在导入时指定 `--portable` 会生成一份新的 ST。原始 XML 保留真实调用关系。

```sh
plcidf ladder import program.ld.xml --portable --output portable.st
```

### 尾递归

对每个尾递归组，仅接受参数类型顺序和返回类型相同、只有标量 `VAR_INPUT` 的函数。函数体须是完整的 `IF`、可选 `ELSIF`、`ELSE` 决策树。每条分支最终给本函数结果赋一个纯表达式，或将组内调用的结果原样返回。条件、实参和结果只允许输入、字面量和基本运算符。例如下列函数在 20 ms 内存测试中使用小整数累加，参数无初值、无保持。

```iecst
FUNCTION Accumulate : INT
VAR_INPUT Count, Running : INT; END_VAR
IF Count <= 0 THEN
    Accumulate := Running;
ELSE
    Accumulate := Accumulate(Count - 1, Running + Count);
END_IF;
END_FUNCTION
```

循环每次先用同一组旧参数计算全部新参数，再一起更新。上例中的加法仍使用递减前的 `Count`。互递归时局部状态变量还记录下一次应执行的函数。遇到结果分支时写入返回值并退出循环。所有步骤都在同一扫描内完成，转换器不设置最大调用深度，也不会超限返回默认值。若原算法可能不终止，转换后的循环也可能不终止。转换不保证满足扫描周期。

### 可逆步进的整数递推

`Down := 1 + Down(N - 1)` 在调用返回后还要做加法，属于非尾递归。若每一次调用的参数都可从下一次参数唯一恢复，转换器可以用两个循环保留原计算顺序。例如下面的减法还要求保留操作数顺序，输入和结果都是无量纲 `INT`，没有保持状态。

```iecst
FUNCTION Down : INT
VAR_INPUT N : INT; END_VAR
IF N > 0 THEN
    Down := N - Down(N - 2);
ELSE
    Down := N;
END_IF;
END_FUNCTION
```

输入为 5 时，第一个循环依次到达 3、1、−1。终止分支采用实际到达的 −1 作为结果。第二个循环依次还原 1、3、5，逐层计算 `1 - (-1) = 2`、`3 - 2 = 1`、`5 - 1 = 4`。每一层都按声明的返回类型保存结果，保持原括号和运算顺序。无须为递归深度分配数组。

- 只接受一个整数输入、整数结果、完整的单层 `IF/ELSE` 和一次直接自调用。类型可选 `SINT`、`USINT`、`INT`、`UINT`、`DINT` 或 `UDINT`。
- 条件必须将输入和十进制整数常量作 `<`、`<=`、`>` 或 `>=` 比较。递归实参必须按正整数字面量向终止分支加减。转换器检查越过边界的最后一步仍在输入类型范围内。例如 `UINT` 的 `N > 0` 分支不能用 `N - 2`，因为从 1 出发会下溢。
- 基值和回算表达式允许整数、原输入、括号及加减乘。拒绝多次调用、动态步长、可变形参、局部状态和无法确认边界的程序。步进范围检查不保证业务结果不会溢出，输入范围仍需结合返回类型验证。

Python 接口 `plc_idf.plcopen_tail.portable_recursion(source)` 仅返回转换后的字符串。无递归时原样返回，无法可靠处理递归时抛出 `ValueError`。`portable_recursion_info(source)` 同时返回状态字典。与 CLI 的 JSON 输出一致，`tail_calls_translated` 表示尾递归已转换，`recurrences_translated` 表示整数递推已转换。同一程序中可同时包含两类。

## 本地验证

```sh
python -m pytest src/plc_idf/tests/test_plcopen_inout.py src/plc_idf/tests/test_plcopen_tail.py src/plc_idf/tests/test_plcopen_recurrence.py
```

可选 [TC6 2.01 XSD 校验](PLCOPEN_XSD.md)检查读写接口及两组递归图的模式。安装本地工具链后，测试还会编译非递归程序及其回读版本，分别验证普通构建与带 `--trace` 的构建，对照上表逐次比较全部接口。

[尾递归回归测试](../../src/plc_idf/tests/test_plcopen_tail.py)将累加器自尾递归、单入口及双入口的奇偶互尾递归分别导出 XML、回读并转换为循环。三组循环版程序通过本地 MatIEC 构建，每组回放八次扫描。用独立的求和和奇偶计算核对结果，其中奇偶测试的最大输入为 32766。

[整数递推测试](../../src/plc_idf/tests/test_plcopen_recurrence.py)覆盖单位递减、步长为 2 的 `DINT` 递减、两种方向的非交换减法和阶乘。五组都通过本地 MatIEC 构建并分别回放十二次扫描。预期结果由独立算式或逐层保存原参数的参考实现给出。

当前固定 MatIEC 版本为 `3a41303bcb4e50403417bc39c63f88981d7d961e`。`stage4/generate_c/generate_c_inlinefcall.cc` 生成了负责传入与写回变量的内联调用函数。`generate_c.cc` 在仅初始化的 `Config0.c` 中屏蔽被调用函数的声明和定义，但保留了内联调用代码，导致 C11 编译器报被调用函数未声明。SDK 在本次构建的 `generated/POUS.c` 中，对匹配该格式的调用函数补上与声明一致的 `__POUS_INIT_ONLY__` 条件。执行实际扫描的 `Res0.c` 保留原有调用和读写顺序。

处理发生在可选跟踪位置校验之后、C 编译之前。构建清单中的 `compiler.init_guard` 记录匹配数量及处理后的 `POUS.c` 哈希，旧构建无需补写此字段。工具链安装目录、ST 源码和设备均不变。以上证据限本地内存回放，未验证厂商 IDE、工业实时性能或真实硬件。
