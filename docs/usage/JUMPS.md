# PLCopen 梯形图的标签和跨网络跳转

`ladder export --plcopen` 将显式跳转写入 PLCopen TC6 的 `label`、`jump` 和 `return` 节点。导入器按连接关系、执行顺序和目标标签恢复控制流。普通分支和循环可还原为 `IF`、`FOR`、`WHILE` 或 `REPEAT`。对具有交叉边、多个回边或自定义目标的网络，可直接保留标签和 `JMP` 供图文编辑。

固定版本 MatIEC 的 `stage1_2/iec_bison.yy` 将 `JMP` 定义在指令表 IL 语法中。本页的 `JMP`、`GOTO` 属于 SDK 支持的 ST 交换写法。交给本地 MatIEC 编译时，请先生成普通 ST。这里的验证只涉及公共 SDK 的本机编译与内存输入输出，不能证明某个厂商的工程能导入、下装或按时完成扫描。

## 试一次跨网络跳转

以下示例在单次扫描内累加至 3，也可以通过 `Skip` 直接跳到最后一个网络。输入和输出均为本机内存值。运行命令前先按[快速上手](../../README.md#-快速上手)安装 SDK。

```bash
demo="$(mktemp -d)"
cat >"$demo/main.st" <<'ST'
(* 20 ms 本机模拟，非保持。Skip 初值 FALSE，CountN 初值 0，单位为次，范围 0..3。
   每次扫描先清零。Skip 为 TRUE 时跳过本次计数，下一次扫描重新读取 Skip。 *)
PROGRAM MAIN
VAR_INPUT Skip : BOOL := FALSE; END_VAR
VAR_OUTPUT CountN : INT := 0; END_VAR
CountN := 0;
IF Skip THEN JMP Finished; END_IF;
CountNext:
CountN := CountN + 1;
IF CountN < 3 THEN JMP CountNext; END_IF;
Finished:
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
ST
plcidf ladder export "$demo/main.st" --plcopen --output-dir "$demo/ld"
plcidf ladder import "$demo/ld/program.ld.xml" --output "$demo/editable.st"
plcidf ladder import "$demo/ld/program.ld.xml" --portable --output "$demo/portable.st"
```

编辑版保留目标标签。转换版新增一个未被占用的局部 `INT` 变量，例如 `LDPC`，并将顺序执行的一组操作放在同一个 `CASE` 分支中。每次扫描从第一组开始，在 `WHILE` 内根据实际条件选择下一组。跳到程序末尾就结束本次扫描，`RETURN` 仍立即返回。被绕过的赋值和功能块调用不执行，因此不会提前更新计数器、边沿检测或定时器状态。

若在 Python 中处理已读入的 ST，可用 `plc_idf.plcopen_jumps.portable_source(source)` 获得相同的普通 ST 字符串。没有显式跳转时直接返回输入。转换会重建程序体，原文注释、行号和图元标识可能变化。保留原始工程，重新编译和采样转换后的文件。若开启[语句轨迹](TRACE.md)，其中也会出现程序计数器的赋值。

## 继续图形编辑或新建本机项目

保留可编辑的显式跳转时，标签改名会同时更新当前程序体中的跳转引用。重定向只改变选中的跳转。原有变量和注释即使同名也不会跟着改名。可以先插入标签，再插入 `JMP` 或带 `IF` 条件的跳转。若新目标会关闭某一可达区域的唯一出口，完整控制图检查会拒绝该修改。

含显式跳转的 XML 创建本机内存工程时需指定 `--portable`。下面的命令接着前面的示例运行，导入后仍需按[本机项目流程](../architecture.md#本地项目的构建与运行)单独构建验证。

```bash
plcidf ladder import "$demo/ld/program.ld.xml" --portable --new-project "$demo/local" --json
```

报告里的 `jumps_translated` 表示是否实际改写了跳转，`dispatch_variable` 是生成的局部变量名，`source_sha256` 对应输出文件。`networks` 统计导入的原图网络。导入不编译程序，也不会覆盖已有文件或目录。

## 带外部库签名的交换

若控制图使用外部指令，导入和导出时显式传入同一份工程内 JSON 签名表。以下命令假定当前应用目录中已有 `main.st` 和 `plcopen-vendor.json`。

```bash
plcidf ladder export main.st --plcopen --vendor plcopen-vendor.json --output-dir exchange --json
plcidf ladder import exchange/program.ld.xml --vendor plcopen-vendor.json --output restored.st --json
```

`vendor_catalog_sha256` 是规范化函数名、引脚、顺序和类型等签名的摘要，可用于核对两次转换的声明是否一致。程序实现不在签名表中，`vendor_execution_verified` 保持 `false`。`--portable` 可转换受支持的控制流，不提供外部库实现。含 `--vendor` 的导入限 `--output`，不能同时创建本机项目。原生结构化 `.ld.json` 采用原文还原，不接受这两个 XML 转换选项。

## 在其他工具中重新连接跳转

再次导入时，XML 里的每个 `jump` 都必须指向同一程序体内真正声明的 `label`。例如，线圈的置位逻辑可能产生内部标签 `STORE6`。如果原图未定义同名目标，外部跳转不能借用它。若图中已声明 `STORE6`，内部标签会自动避开该名称。

导入器尝试把跳转折回分支和循环，并将候选程序重新展开，逐项核对目标、条件、调用和写入顺序。若候选丢失了标号或改变了控制边，导入器会保留显式跳转并重新校验。仅把循环标签改为 `FORHEAD1`，不会将 `WHILE LE(I, 3, 2)` 错折为 `FOR I := 1 TO 3`。三个操作数的比较需要同时满足 `I <= 3` 和 `3 <= 2`，后一个条件为假。

同一入口可以有多个连续标签。检查 `FOR` 初始化是否被跳过时，这些标签视为同一个入口。若跳转从循环外直接进入该入口，跳过计数器赋初值，导入会拒绝这条路径。

## 检查边界

- 标签在同一个程序体中按大小写无关的 IEC 名称匹配。可以使用前向跳转、后向跳转、多个跳转指向同一个标签、连续标签和末尾标签。导入显式跳转时统一写作 `JMP Target;` 或 `IF Condition THEN JMP Target; END_IF;`。
- 未声明、重复和使用保留字的标签会被拒绝。导入器还会检查可达控制区域是否存在通向返回或扫描结束的路径，并拒绝能够识别的绕过 `FOR` 计数器初始化的外部跳转。
- 对依赖变量值的回边，结构检查无法保证每种输入都会退出。转换不会擅自增加迭代上限或跨扫描暂停。先在本机用包含边界值和退出条件的测试验证最坏情况耗时。
- 本机转换目标为单个 `PROGRAM`。不支持跨 POU 跳转或直接转换辅助函数体里的显式跳转。源程序与转换结果各限 128 KiB，图形解析最多 128 个网络，控制流检查最多 1024 个步骤。

## 复验

```bash
python -m pytest src/plc_idf/tests/test_plcopen_jumps.py src/plc_idf/tests/test_plcopen_flow.py src/plc_idf/tests/test_plcopen_control_edges.py
```

静态测试覆盖目标绑定、非法环路、XML 节点顺序变化和往返稳定性。安装固定版本 MatIEC 后，测试还会编译转换后的普通 ST，并用连续扫描核对多回边、跨两层循环退出、跳过边沿检测和提前返回。
