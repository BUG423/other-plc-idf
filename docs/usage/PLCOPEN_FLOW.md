# 编辑 PLCopen 梯形图与 ST

装箱示例有 22 个源网络。只需要一份 ST 文件，编辑器可以同时处理这份程序的梯形图和 PLCopen TC6 2.01 XML。示例运行在本机内存，周期为 20 ms，无保持变量或物理 I/O。

## 在图上改参数

```bash
plcidf init projects/structured_lab --template structured
plcidf -C projects/structured_lab edit --verify --trace
```

已有装箱工程只需运行第二行。打开终端打印的本机网址，选择第一组场景。

1. 点击第 2 个网络。选中 `SEL` 的 `IN0`，把 `A_G` 换成 `B_G`。在 ST 页能看到 `SEL(REVERSE, B_G, C_G)`。这只改变该调用的一个实参。
2. 点击编辑区顶部的 **XML**。可以看到对应该操作的 `block`、`inputVariables` 和实际连接。窗口仍与右侧梯形图联动。撤销后，原来的连接会恢复。
3. 在 XML 中把第一处 `<expression>3000</expression>` 改成 `<expression>2999</expression>`。等待解析通过，右侧第一个 `LIMIT` 的 `MX` 和 ST 里的上限都会更新。未闭合的 XML 会保留在输入框，禁止将上一版 ST 当作新结果保存。可以修正，或点“放弃本次 XML 修改”。
4. 撤销修改回到已保存版。点 **校验 LD 往返**，编辑器导出图，再把图转换为 ST，使用相同的场景分别编译运行，逐扫描比较全部输入输出。改动后按钮改为 **对比已保存版**。试把第 12 个网络的 `FOR` 终止值改成 2，首个场景第一次扫描的 `COUNTED` 将由 3 变为 2。

![XML 连接、嵌套 SEL 和 LIMIT 的引脚及对应采样](../assets/plcopen-edit.png)

**保存 ST** 只保存当前工程源文件。XML 修改会重新生成声明和语句，可能改变注释、大小写与排版。仅移动图元不影响 ST。需要保留当前 XML 时使用 **导出 LD**。之后修改 ST 或梯形图会根据程序重新布局。要保存原始注释和排版，可在转换前导出 ST 或使用[结构化 LD](STRUCTURED_LD.md)。

## 编辑跨网络调用和跳转

每次有效的 ST 或图形修改都会在后台生成 XML 并回读。XML 按钮变成黄色感叹号时，点击可查看无法转换的原因。没有通过检查的 XML 不会替换当前 ST。切换程序单元时，函数或实例仍然指向同一个工程源文件。

![本机 20 ms 内存任务。COUNTER 和 HEARTBEAT 分别绑定函数和功能块的双向引脚，监视栏显示八个点](../assets/ld-reference.png)

| 操作 | 可观察的结果 |
| --- | --- |
| 选择 [跨网络跳转](JUMPS.md) 的条件触点 | 切换常开和常闭、修改条件或改接目标，XML 更新相应连接。点击“定位网络”可跟随回边 |
| 点击标签并改名 | 同一程序单元内指向该标签的跳转同步更新，其他同名变量和注释不变 |
| 点击 [双向引脚](PLCOPEN_INOUT.md) | 改接同类型的可写实参。↔ 旁显示实参的扫描末值，独立采样到的实例字段仍可在监视栏查看 |
| 在单元列表选择自递归或互递归函数 | 修改调用实参、终止条件或返回值。保留真实调用关系，函数局部值不绑定主程序同名变量 |
| 工程根目录提供 [plcopen-vendor.json](VENDOR.md) | 检查外部函数、功能块和过程的指令名、引脚类型与读写方向。签名更改后需重启编辑器 |

![离线编辑示例。HEARTBEAT 条件触点连接 JMP，点击目标可定位网络 06。外部指令只有声明，未采样接口显示未知](../assets/ld-jump.png)

**转换为 MatIEC ST** 会改写当前草稿，可撤销。支持主程序中的显式跳转，以及符合条件的[尾递归和单参数整数递推](PLCOPEN_INOUT.md)。先检查生成的程序，再验证或保存。逐扫描对比会在临时副本中进行所需转换，并在结果中标明。若两边都经过转换，一致性证据限于转换后的两次运行。外部声明不提供库代码，也不能证实厂商块的执行结果。

导入时会检查跳转目标、控制流和动作的先后顺序。即使将标签改名为 `CASEEND1` 或 `FORHEAD3`，也要把候选结构重新展开，确认边和操作数一致后才恢复为 `CASE` 或 `FOR`。不能确认结构时尽量保留显式跳转。缺少真实目标或可能绕过循环初始化的连接会报错。

## 只交换文件

```bash
work=$(mktemp -d)
plcidf ladder export examples/open_linux/structured/main.st \
  --plcopen --output-dir "$work/ld" --json
plcidf ladder import "$work/ld/program.ld.xml" --output "$work/restored.st" --json
```

导出生成可单独导入的 `program.ld.xml`、连线图 `program.ld.svg` 和检查摘要 `ladder.json`。不覆盖已有目录或文件。装箱示例导入只需要 XML。涉及外部库时，导入和导出均需用 `--vendor` 提供匹配的签名表。摘要里的网络数包含控制节点，装箱示例有 49 个操作与控制节点，回导后还原为 22 个源网络。可以按[官方 XSD 检查步骤](PLCOPEN_XSD.md)单独验证文件。

```python
from pathlib import Path
from plc_idf.ladder import export_ladder
from plc_idf.ladder_import import parse_ld

source = Path("examples/open_linux/structured/main.st").read_text(encoding="utf-8")
drawing = export_ladder(source, plcopen=True)
result = parse_ld(drawing["xml"])
print(result["networks"], result["cycle_ms"], result["outputs"])
```

## 如何保持执行顺序

图按 [TC6 2.01 图元说明](https://www.plcopen.org/download_file/force/5087ac70-cfa8-4ff6-ae33-ae67a71fd0b2/342/) 使用标准的 `body/LD`、接线点、操作数、块、标签、跳转和返回。没有隐藏 ST 程序或需要专用读取器的厂商数据。以下重建规则属于本 SDK 支持的交换范围。

| 原控制结构 | 图中如何表示 | 回导时核对什么 |
| --- | --- | --- |
| IF、ELSIF、ELSE | 条件不成立时跳到下一分支，匹配后跳过后续分支 | 条件连接、各分支的目标和共同终点 |
| CASE | 单值、整数范围或列表形成比较网络 | 选择表达式、上下界和各分支跳转。可识别时恢复 CASE |
| FOR | 初始化、比较、递增或递减、回跳与出口 | 计数变量、比较方向和非零整数常量步长 |
| WHILE、REPEAT | 入口测试或末尾测试及回跳 | 首次判断的位置、循环体和出口 |
| EXIT、RETURN | 跳至当前循环出口，或执行 return | 跳转不穿越不相关控制区 |
| 定时器、计数器、用户块 | 声明和调用分开，参数按引脚名连接 | 只在原有分支执行调用，保留实例和输出映射 |
| 上升沿、下降沿 | 导入边沿触点或线圈后分配独立触发器 | 检测触点操作数或线圈上游通路，分支被跳过时不更新实例 |

一个程序单元内按完整且唯一的正数 `executionOrderId` 读取，全部缺省或为零时要求 XML 顺序即执行顺序。图元位置不参与逻辑判断。条件分支和回跳使用实际连线、目标和语句顺序重建。标签前缀可以帮助选取等价的结构化写法，不能覆盖已修改的比较或连线。整数函数调用与运算符有时会在不同位置发生截断。显式 `ADD(A,B)` 可生成 `ADD_UINT` 等带类型的块，保留函数边界。负号和依赖上下文类型的运算可以使用单个经过检查的 `inVariable/expression`。

## 适用范围

- 一个周期程序，可带按依赖顺序声明的标量接口函数和功能块。支持命名结构体、数组、动态下标、简单初值和部分保持属性。详见[声明和程序单元](PLCOPEN_XSD.md)。函数和功能块支持范围由本地声明和目标编译器共同决定。
- 含跳转、数组、命名类型或多程序单元的图按有序模式读取。表达式连接及一对一命名连接器须在同一操作中使用，不能把一条未消费的数据线跨过赋值、调用或控制节点。无跳转的普通标量网络另有[共享连线和扇出规则](LD_IMPORT.md)。
- 每个受支持的源单元受编辑器的 128 KiB、128 个源网络和控制层数限制。单元的 XML 图不超过 8192 个节点，编辑器和命令行交换文件上限为 4 MiB。
- 交叉边或多条回边可用显式跳转表示。未知目标、没有出口的可达闭环、绕过计数循环初始化、无法确认的读写绑定、递归功能块实例、未知指令签名、未支持的厂商执行扩展及不明确的地址绑定会报错。应用本身的接口清单不会跟随导入自动重写。
- XML 往返与本机编译测试见 `src/plc_idf/tests/test_plcopen_flow.py` 和 `test_plcopen_pous.py`。输入覆盖、循环终止、地址、溢出、非有限值、掉电保持、厂商导入与设备执行须分别验证。接口对比仅覆盖实测初态、场景和扫描点。
