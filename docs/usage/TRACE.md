# 逐语句执行轨迹与复合变量监视

`open-linux` 在 Linux 和 macOS 本机运行 MatIEC 生成的程序。普通监视显示扫描结束时的值。若某一行在同一扫描内多次赋值，开启 `--trace` 可以看到每次赋值完成后的值和功能块返回时的引脚。该开关只用于本地构建，设备项目的观测能力由项目适配器提供。

## 从一次启动延时看执行顺序

先按[快速上手](../../README.md#-快速上手)安装 SDK 和工具链。以下命令使用临时目录和公共电机模板，不访问 PLC。

```bash
demo="$(mktemp -d)/motor"
plcidf init "$demo" --template motor
plcidf -C "$demo" watch --verify --trace
```

打开终端输出的本机网址，选择 `start_delay_boundary`，切到“执行轨迹”。在 20 ms 模板的第 1 次扫描，`START_EDGE.Q` 为真，`REQUESTED` 置位，`STARTUP_DELAY.ET` 为 0 ms。第 2 次扫描没有再次执行置位语句，`REQUESTED` 仍然为真。第 4 次扫描达到 60 ms，`STARTUP_DELAY.Q` 和 `MOTOR` 为真。第 6 次扫描收到停止信号，执行复位语句。可点击行号定位 ST 原文。

需要保存报告或独立 HTML 时，可单独执行以下命令。

```bash
plcidf -C "$demo" verify --trace --json
plcidf -C "$demo" watch --replay --output "$demo/motor-trace.html" --json
```

`--replay` 仅读取已有报告与采样证据，无法为过去的普通构建补录事件。HTML 带有源码与观测值，请留在应用工程内。对实时运行的本地程序，先在[构建与运行流程](../architecture.md#本地项目的构建与运行)的 `build --execute` 上增加 `--trace`，再部署、启动该构建，用 `watch --run-id <运行标识>` 查看。浏览器关闭不会暂停控制程序。

## 如何读采样

| 字段 | 含义 |
| --- | --- |
| `values` | 项目声明的输入和输出，原有可写入的场景输入范围不变 |
| `watch`、`watch_types` | 当前扫描结束时能读取的局部变量、复合变量成员、功能块引脚及其类型 |
| `trace_sites` | 开启轨迹的构建结果和运行监视报告中列出的可记录语句。包括编号、ST 行列、目标、动作和读回类型 |
| `trace` | 当前采样扫描实际执行的事件，按执行顺序排列。未开启时没有该字段 |
| `trace_dropped` | 本次扫描因容量不足或实际地址未覆盖而省略的事件数。记录停止后程序继续正常执行 |
| `watch_omitted`、`watch_limited` | 构建和监视报告中的预算省略数与布局解析限制标记。遍历受限时省略数是下界 |

每个事件的 `site` 是静态位置编号，`line`、`column` 从 1 开始。执行顺序取决于事件在 `trace` 中的位置。循环会反复出现同一个编号，自定义功能块内部的赋值可能先于上级调用返回。例子中的第 1 次扫描包含以下事件。

```json
{"site":4,"line":22,"column":5,"target":"REQUESTED","kind":"assign","values":{"REQUESTED":true}}
```

`assign` 读取赋值后的目标，`call` 读取调用返回时已绑定的块成员，`read` 记录表达式实际取得的动态数组元素。只记录已识别且执行到的语句。未出现事件时，先核查 `trace_sites` 是否包含该语句、`trace_dropped` 是否为零。通路预览基于扫描末值，不能用它倒推出某一时刻的每个中间操作数。

## 观察循环里真正访问的数组元素

`structured` 模板在同一扫描内按顺序读取三件物品。运行以下命令，选择 `full_tray_three_additions` 场景并定位到 `TOTAL_G := TOTAL_G + TRAY[IDX];`，就能逐次核对物品重量与累加结果。

```bash
tray="$(mktemp -d)/tray"
plcidf init "$tray" --template structured
plcidf -C "$tray" watch --verify --trace
```

| 读取事件 | 实际值 | 紧接着写入的 TOTAL_G |
| --- | ---: | ---: |
| `TRAY[1]` | 120 g | 120 g |
| `TRAY[2]` | 230 g | 350 g |
| `TRAY[3]` | 350 g | 700 g |

新轨迹构建在运行清单中标记 `trace_layout=2`。站点在 `dynamic=true` 时，以 `target` 保留大写的源码路径和实例前缀，以 `types` 列出允许绑定的具体元素。读站点的 `line`、`column` 指向右侧读取操作数的起点，`statement` 指向所属赋值的站点号。事件中只会出现实际元素名及对应的一个值。`A[I] := A[I] + 1;` 先产生读事件，再产生写事件。条件短路时，被跳过的读取没有事件。旧轨迹包仍按原有的静态站点验证。

## 可观测范围

- 新构建自动解析 MAIN、结构体、静态数组及自定义功能块的可读叶子。名称按 IEC 大小写规则转为大写。数组保留十进制声明下界，可用负数和多维下标，例如 `GRID[-1,5]`、`TABLE1[1].N`、`SENSOR.V[0]`。维度与 C 布局不符时不猜测地址。
- 可读类型为 BOOL、SINT、USINT、INT、UINT、DINT、UDINT、BYTE、WORD、DWORD、REAL、LREAL 和 TIME。TIME 为毫秒数，可含小数。局部浮点非有限值为 `null`，界面显示未知。I/O 的类型和断言仍遵循原有标量契约。
- 支持 R_TRIG、F_TRIG、SR、RS、TON、TOF、TP、CTU、CTD、CTUD（含 DINT、UDINT 变体）、HYSTERESIS、DERIVATIVE、INTEGRAL、PID、RAMP、SEMA 的已核对引脚。自定义实例可沿层级读取，例如 `WRAP.EMBED.EDGE.Q`。不展开隐式 EN/ENO、标准块的私有状态、指针、外部地址、字符串及 64 位整数。
- 轨迹覆盖 MAIN 和自定义功能块中的可定位标量赋值、数组元素赋值及功能块调用。动态写入支持多维下标和结构体字段。动态读取支持赋值右侧唯一的直接下标访问，可包含算术、布尔短路和部分内置函数，例如 MAX、MIN、ABS、LIMIT。读写同时出现时，左侧限单组下标且不含括号。
- 对含多个数组读取、嵌套下标、XOR、未知调用或输出绑定的表达式，保留能确认的写事件，不推断读事件。整组复制、函数内部、条件判断本身、块调用的实参读取与编译器隐式操作也未逐项跟踪。下标必须在应用声明的有效范围内，轨迹不会替应用检查或改写越界访问。
- 每个构建最多 128 个轨迹位置、4096 个动态候选字段绑定，每条事件最多 32 个标量。单扫描最多保留 32 条事件并受 4 KiB 轨迹预算约束。布局遍历最多 4096 个节点、12 层、8 个数组维度。启用轨迹会预留部分采样空间，大工程可观察的内部变量数量因此可能减少。即使某些字段因扫描末空间不足而省略，它们仍可能在逐语句轨迹里出现。
- 场景回放逐扫描记录，IEC 时间从零开始。实时模式只报告采样到的扫描，不拼接、补写中间扫描。插桩和采样有额外开销，不能据此认定设备时序或硬实时性能。

## 来源与校验

固定版 MatIEC 的 `lib/C/accessor.h` 和生成的 `POUS.h` 定义标量包装、复合存储及功能块实例。标准引脚依据 `lib/C/iec_std_FB.h`。SDK 结合 ST 声明恢复数组下界，C 访问表达式仅由已核验的生成结构构造。

打开轨迹时，SDK 编译原文，再对临时副本插入内部编号标记并运行一次 MatIEC。剥离标记后的 `POUS.c` 必须与原始生成结果按字节一致。检查通过后在对应位置采样，多个同类型实例用实际接收对象区分。检查失败会拒绝本次轨迹构建。工具链、源码、运行程序和构建身份继续参与原有证据校验。

动态站点还会核对本机 MatIEC 的读写宏和相邻赋值结构。写入时保留原强制标志检查及左值求值次数，在实际执行赋值时取得目标地址。读取时将原始地址交给同类型的本机函数，取一次值后同时用于计算和记录。两者都只按真实地址匹配已验证的 IEC 字段，不重复计算下标。若动态赋值被强制标志跳过，右侧读取和写入都不会产生事件。应用 ST 源码不变。

```bash
python -m pytest src/plc_idf/tests/test_scan_trace.py src/plc_idf/tests/test_dynamic_trace.py src/plc_idf/tests/test_watch_runtime.py
```

有工具链时会真实编译局部数组、结构体、嵌套实例、分支和循环，并比较开启与关闭轨迹时的输出。无工具链时只执行静态检查。更多监视方式见[变量与梯形图监视](WATCH.md)。
