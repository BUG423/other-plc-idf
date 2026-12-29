# 一盘三件，四种装箱规则

这个内存模拟每 20 ms 处理一盘三件物品。切换模式，观察同一组重量如何改变循环次数、装箱顺序和输出。程序以 ST 保存，可在本地编辑器中直接修改图形网络和对应的 ST。无需连接设备。

## 从第一次扫描看累加过程

从 SDK 创建工作副本时可运行 `plcidf init tray_demo --template structured`，然后进入 `tray_demo`。若已在本工程目录，直接运行以下命令。

```sh
plcidf check --json
plcidf edit --verify --trace
```

打开终端打印的本机地址，选择 `full_tray_three_additions` 的第一次扫描。在 ST 中定位 `TOTAL_G := TOTAL_G + TRAY[IDX];`，查看右侧对应网络。三次写入都在一次扫描内完成。

| 取件次序 | 当前件重 | 累计重量 TOTAL_G | 最重单件 PEAK_G |
| --- | ---: | ---: | ---: |
| A | 120 g | 120 g | 120 g |
| B | 230 g | 350 g | 230 g |
| C | 350 g | 700 g | 350 g |

目标为 500 g。模式 0 取完三件，`REACHED` 为真。切到 `exit_before_excess` 的第一次扫描，输入重量不变。模式 1 在第三件加入前执行 `EXIT`，因此总重为 350 g，最重单件为 230 g。

试着在图形网络中把累加表达式换成 `TRAY[IDX] + TOTAL_G`，检查左侧 ST 的变更，再点击“验证草稿”。两个操作数交换后，原有场景仍应通过。需要恢复可用“撤销”。编辑器的结构化网络保留循环与数组下标，本例不承诺把这些语句完整导出为独立 PLCopen LD 文件。

## 输入与边界

`A_G`、`B_G`、`C_G` 和 `TARGET_G` 均为 INT，单位为克。程序用 `LIMIT` 将每件重量限制到 0 至 1000 g，目标限制到 0 至 3000 g。`REVERSE` 为假时依次取 A、B、C，为真时用 `SEL` 改为 C、B、A。零克物品也占一个位置。

| MODE | 控制结构 | 装箱规则 |
| ---: | --- | --- |
| 0 | CASE 范围 0..1、FOR | 全部装入 |
| 1 | FOR、IF、EXIT | 下一件会超出目标时停止。刚好等于目标允许装入，不会跳过超重件继续挑选 |
| 2 | WHILE | 先检查目标，再取件。目标为零时不取件 |
| 3 | REPEAT | 先取一件，再检查目标。目标为零时也取一件 |
| 其他 | ELSE、RETURN | 输出清零，VALID 和 REACHED 均为假。下次扫描可立即恢复 |

每次扫描都重新计算 `COUNTED`、`TOTAL_G`、`PEAK_G`、`REACHED`、`VALID`。有效模式下，最多取三件，`REACHED` 表示总重至少达到目标，`VALID` 为真。所有标量初值为零或假，无 RETAIN。演示依赖本地 MatIEC 工具链，扫描时间采用虚拟 IEC 时间。

## 复验

```sh
plcidf verify --trace --json
plcidf edit --replay
```

`scenarios.json` 还覆盖倒序、空盘、上下限、无效模式清空和恢复。每个场景从独立初态开始，步骤只修改指定的输入。仅在本地内存中执行，无物理绑定或现场控制功能。
