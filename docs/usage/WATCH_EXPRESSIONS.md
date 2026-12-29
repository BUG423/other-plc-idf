# 图形监视与编辑中的表达式

本页适用于 PLC-IDF 本地主机的图形监视、回放和编辑草稿。程序的业务逻辑仍由项目 ST 决定。图形解析只检查声明、表达式和源码位置。执行结果来自选定构建的实际采样。此处的支持范围不能直接推到 PLCopen XML 导出、特定厂商编译器或实体 PLC。

## 看懂动态下标

下面的片段取自本地编译测试。任务周期为 20 ms，PICK、GO、VAL 为输入，BADGE、OUT_VAL 为输出，全部非保持，初值为零。IDX 根据 PICK 选择第 0 或第 1 项。数值无量纲。

```iecst
TYPE
    ITEM : STRUCT
        ACTIVE : BOOL;
        NUM : REAL;
    END_STRUCT;
    BANK : ARRAY[0..1] OF ITEM;
END_TYPE
PROGRAM MAIN
VAR
    TABLE1 : BANK;
    IDX : INT := 0;
    PICK, GO, BADGE : BOOL := FALSE;
    VAL, OUT_VAL : REAL := 0.0;
    EDGE1 : R_TRIG;
END_VAR
IDX := SEL(PICK, 0, 1);
TABLE1[IDX].ACTIVE := GO;
TABLE1[IDX].NUM := LIMIT(0.0, ABS(VAL * 2.0) + MAX(VAL, 1.0), 50.0);
EDGE1(TABLE1[IDX].ACTIVE);
BADGE := NOT (PICK XOR GO) AND (MAX(TABLE1[IDX].NUM, 2.0) > 3.0);
OUT_VAL := TABLE1[IDX].NUM;
END_PROGRAM
```

- **静态成员**如 `TABLE1[1].NUM` 对应同名采样点。源码中带空格的常量下标会规范化。采样未覆盖时显示未知。
- **动态成员**如 `TABLE1[IDX].NUM` 保留下标表达式。图形检查维度、字段及下标的整数类型，无法证明运行时取值始终在界内。即使本帧最后的 IDX 为 1，也不能由此断定上面的写操作落在第 1 项。开启[执行轨迹](TRACE.md)后，可跟踪的数组读写会直接显示当时访问的元素。
- **时间顺序**会影响读数。如果后续语句可能改写某个触点，扫描末值无法证明先前读取的状态。一次动态写入使该数组较早的读取存在不确定性，其他独立输入仍可使用其末值。无法分析的 ST 语句按可能影响任意变量处理。
- **功能块**展示已声明的输入和输出引脚。位置参数按输入声明顺序识别。已有位置参数可以原位替换。新增或改为命名参数请在 ST 中完成。引脚采样表示扫描末值，判断某次调用是否执行请查阅[语句跟踪](TRACE.md)。
- **函数与比较**保留原始调用、参数顺序和嵌套结构。含调用或动态下标的触点显示未知。计算所得赋值目标如 OUT_VAL 仍可显示实际采样。

## 可以识别的表达式

| 类别 | 常用写法 |
| --- | --- |
| 逻辑、比较和分组 | `NOT (A XOR B)`、`A AND (B OR C)`、`X <> Y`、`X >= 5` |
| 数值和位运算 | `+`、`-`、`*`、`/`、`MOD`、`**`、`WORD#16#FF_FF`、`SHL`、`SHR`、`ROL`、`ROR` |
| 选择和限制 | `MIN`、`MAX`、`LIMIT`、`SEL`、`MUX`、`MOVE` |
| 数学和转换 | `ABS`、`SQRT`、`LN`、`LOG`、`EXP`、三角函数、`TRUNC`、`INT_TO_REAL` 等标量转换 |
| 函数形式的计算和比较 | `ADD`、`SUB`、`MUL`、`DIV`、`EXPT`、`GT`、`GE`、`EQ`、`NE`、`LE`、`LT` |
| 数组与结构体 | `BANK1[I].READY`、`GRID[1, J MOD 2]`、`GROUPS[INDEXES[I]].VALUE` |

部分内置函数接受完整的命名形参，如 `LIMIT(MX := 1.0, MN := -1.0, IN := ABS(IN := X))`。签名来自本地 MatIEC 标准库及与图形导出共用的形参表。图形解析不会执行函数，也无法替代实际编译器的重载选择、数值溢出、除零或下标越界检查。

## 编辑与验证边界

图形编辑使用原始字符范围定位目标、引脚和表达式。若一次分支编辑需要展开并复制含调用或动态下标的表达式，应整体修改右值或在 ST 中改动。这样可以保留各操作的求值次数和顺序。可确认边界的自定义函数和未知调用可通过[指令引脚](INSTRUCTIONS.md)修改。没有独立采样的表达式结果保留未知。修改后请用同一组输入回放，逐扫描核对 I/O、内部值和实际可跟踪的事件。

Python 入口 `logic_model(source, dynamic=True)` 启用动态下标投影。旧调用 `logic_model(source)` 继续将动态语句保留为 ST。编辑器默认启用动态下标。触点 `unobserved` 表示该子表达式没有独立测量值，`before_write` 表示它可能在采样前被改写。网络 `dynamic_target` 也覆盖动态输出映射。功能块的 `pin_types` 列出已声明的公开引脚类型。`pin_ranges` 使用原始源码的 Unicode 字符偏移，左闭右开，`positional` 标记位置参数。范围仅适用于同一份源码。

解析限制包括单次调用最多 32 个实参、最多 32 层表达式递归和最多 4 层嵌套下标。类型展开最多 4096 个节点、12 层结构和 8 个数组维度。规模或语义超出范围时保留 ST 原文。对应验证见 [test_watch_expressions.py](../../src/plc_idf/tests/test_watch_expressions.py)。
