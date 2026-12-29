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
| `trace_dropped` | 本次扫描超过记录容量后省略的事件数。程序继续正常执行 |
| `watch_omitted`、`watch_limited` | 构建和监视报告中的预算省略数与布局解析限制标记。遍历受限时省略数是下界 |

每个事件的 `site` 是静态位置编号，`line`、`column` 从 1 开始。执行顺序取决于事件在 `trace` 中的位置。循环会反复出现同一个编号，自定义功能块内部的赋值可能先于上级调用返回。例子中的第 1 次扫描包含以下事件。

```json
{"site":4,"line":22,"column":5,"target":"REQUESTED","kind":"assign","values":{"REQUESTED":true}}
```

`assign` 读取赋值后的目标，`call` 读取调用返回时已绑定的块成员。只记录已识别且执行到的语句。未出现事件时，先核查 `trace_sites` 是否包含该语句、`trace_dropped` 是否为零。通路预览基于扫描末值，不能用它倒推出某一时刻的每个中间操作数。

## 可观测范围

- 新构建自动解析 MAIN、结构体、静态数组及自定义功能块的可读叶子。名称按 IEC 大小写规则转为大写。数组保留十进制声明下界，可用负数和多维下标，例如 `GRID[-1,5]`、`TABLE1[1].N`、`SENSOR.V[0]`。维度与 C 布局不符时不猜测地址。
- 可读类型为 BOOL、SINT、USINT、INT、UINT、DINT、UDINT、BYTE、WORD、DWORD、REAL、LREAL 和 TIME。TIME 为毫秒数，可含小数。局部浮点非有限值为 `null`，界面显示未知。I/O 的类型和断言仍遵循原有标量契约。
- 支持 R_TRIG、F_TRIG、SR、RS、TON、TOF、TP、CTU、CTD、CTUD（含 DINT、UDINT 变体）、HYSTERESIS、DERIVATIVE、INTEGRAL、PID、RAMP、SEMA 的已核对引脚。自定义实例可沿层级读取，例如 `WRAP.EMBED.EDGE.Q`。不展开隐式 EN/ENO、标准块的私有状态、指针、外部地址、字符串及 64 位整数。
- 轨迹覆盖 MAIN 和自定义功能块中的可定位标量赋值、常量下标元素赋值及功能块调用。未覆盖动态下标赋值、整组复制、表达式中每次读取、通用函数内部、分支判断本身与编译器隐式操作。即使动态下标赋值没有轨迹，已绑定的数组元素仍可在扫描末观察。
- 每个构建最多 128 个轨迹位置，每处最多 32 个标量。单扫描最多保留 32 条事件并受 4 KiB 轨迹预算约束。布局遍历最多 4096 个节点、12 层、8 个数组维度。启用轨迹会预留部分采样空间，大工程可观察的内部变量数量因此可能减少。
- 场景回放逐扫描记录，IEC 时间从零开始。实时模式只报告采样到的扫描，不拼接、补写中间扫描。插桩和采样有额外开销，不能据此认定设备时序或硬实时性能。

## 来源与校验

固定版 MatIEC 的 `lib/C/accessor.h` 和生成的 `POUS.h` 定义标量包装、复合存储及功能块实例。标准引脚依据 `lib/C/iec_std_FB.h`。SDK 结合 ST 声明恢复数组下界，C 访问表达式仅由已核验的生成结构构造。

打开轨迹时，SDK 编译原文，再对临时副本插入内部编号标记并运行一次 MatIEC。剥离标记后的 `POUS.c` 必须与原始生成结果按字节一致。检查通过后在对应位置采样，多个同类型实例用实际接收对象区分。检查失败会拒绝本次轨迹构建。应用源码、右侧表达式和控制流程保持原样。工具链、源码、运行程序和构建身份继续参与原有证据校验。

```bash
python -m pytest src/plc_idf/tests/test_scan_trace.py src/plc_idf/tests/test_watch_runtime.py
```

有工具链时会真实编译局部数组、结构体、嵌套实例、分支和循环，并比较开启与关闭轨迹时的输出。无工具链时只执行静态检查。更多监视方式见[变量与梯形图监视](WATCH.md)。
