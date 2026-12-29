# ST 与梯形图双向编辑

项目的 ST 文件保存实际控制逻辑。图形操作直接修改同一份 ST 草稿，并在修改后重新解析。保留其他程序单元、变量声明、任务周期、配置和未涉及的源码。可以在保存前逐行核对差异。

在 SDK 根目录打开本地示例副本，避免改动仓库示例。

```bash
plcidf init /tmp/motor_editor --template motor
plcidf -C /tmp/motor_editor edit --verify
```

打开命令返回的本地地址。选择 `STARTUP_DELAY` 功能块，把输入引脚 `PT` 的值由 `T#60ms` 改为 `T#80ms`。ST 草稿只有该时间值发生变化。点击“验证草稿”后，原来要求在 60 ms 启动的场景应失败。撤销后再次验证，可对比原始行为。此操作在本地临时工程中编译运行，不下装设备。

## 图形与源码如何对应

- 普通线圈对应布尔赋值的右侧。触点支持常开、常闭、比较、串联和并联。数值赋值显示计算式与写入目标。
- 分支内的 `TRUE` 或 `FALSE` 赋值显示为置位或复位。图上可编辑的触点对应本层 `IF` 或 `ELSIF` 的直接条件。改动条件会影响同一分支的所有语句，也会影响后续分支是否有机会执行。`ELSE` 没有独立条件。
- 有条件的普通赋值分别保留分支条件和赋值表达式。条件不满足时，ST 跳过本次写入。梯形图不会自动增加保持逻辑。
- 标准功能块显示已声明实例的引脚。可改动定时器的 `IN`、`PT`，边沿检测的 `CLK`，计数器的计数、复位与预置输入等。输出映射使用 `=>`，需要同类型可写变量。
- 在主程序之前声明、使用受支持标量输入和输出的自定义功能块，也可编辑调用引脚。按位置传入的参数可以原位修改，新增引脚请在 ST 中处理。要修改块内逻辑，可[选择实例进入共享定义](EDIT_UNITS.md)。
- 可编辑声明过的数组元素和结构体字段，例如 `BITS[-1]`、`ITEM.READY`、`BITS[i + 1]`。动态下标会检查数组维数和整数类型。运行中是否越界取决于实际索引，扫描末值不能反推此前访问的元素。嵌套标准函数可保留为表达式，例如 `ABS(MAX(data, 3.2)) > 1.0`。
- 多条并联路径可能共用一个源码触点。例如 `A AND (B OR C)` 的两条路径都包含 `A`。单独修改其中一个 `A` 时，编辑器会在当前表达式内展开相应串并联结构，使另一路保持原逻辑。若展开会抹掉注释，或可能重复计算函数、动态下标等，须改用整个表达式编辑。
- 拖动排序只能穿过同一执行层级内连续、可编辑且没有附带注释的语句。排序会改变扫描内的求值顺序。删除操作保留分支和循环中的最后一条语句。删除最后一个触点时，须在表达式中明确选择 `TRUE` 或 `FALSE`。
- `analyze_unit` 会把可确认边界的调用转换成[可改引脚的指令节点](INSTRUCTIONS.md)。基础 `analyze` 中未识别的调用或无法投影的完整语句保留为 ST 片段。选中后可通过“编辑 ST 块”局部改写。片段可以改成多条完整语句，确认后重新生成网络。无法确定程序边界时，请使用 ST 文本视图。

## 分支、循环和跳转

图形按源码顺序列出每条语句及其由外到内的控制层级。例如下面的片段在外层 `CASE` 匹配时依次检查三个数组元素，发现首个有效位就退出本层循环。假定程序声明了整数 `mode`、`idx` 和 `found`，以及布尔数组 `bits[1..3]`。

```iecst
CASE mode OF
    1, 3..5:
        FOR idx := 1 TO 3 DO
            IF bits[idx] THEN
                found := idx;
                EXIT;
            END_IF;
        END_FOR;
    ELSE
        found := 0;
END_CASE;
```

选中 `found := idx;` 可分别修改所在 `CASE` 的选择表达式或分支标签、`FOR` 的起点终点和步长、`IF` 的判断条件。共享控制头只修改一处，所有受影响的子网络同步更新。

| 结构 | 可修改的控制字段 | 语义和限制 |
| --- | --- | --- |
| `IF`、`ELSIF` | `condition` | 以先匹配的分支为准。`ELSE` 没有独立条件 |
| `CASE` | `selector`、`labels` | 选择表达式为整数。标签支持带符号十进制整数、列表和闭区间。分支间不能重叠。`ELSE` 只允许改选择表达式。含符号标签时保留子网络，选择表达式和标签须在 ST 中修改 |
| `FOR` | `from`、`to`、`by` | 保留计数器名，禁止图形写入当前循环计数器。缺省步长为 1，修改后才插入 `BY`。拒绝字面量零步长 |
| `WHILE` | `condition` | 每次进入循环体前检查，为真时执行 |
| `REPEAT` | `condition` | 先执行循环体，`UNTIL` 为真时退出 |
| `EXIT`、`RETURN` | `jump` 操作 | `EXIT` 仅允许在循环内使用，退出最近一层循环。`RETURN` 结束本次程序调用 |

单个整数变量的 `CASE` 用等值或上下界比较表示标签，`ELSE` 匹配各区间以外的值。循环体只展示一份，不展开迭代。循环、复杂选择表达式、无法解析的条件及可能受提前返回影响的语句标记 `flow_unknown`，不依据扫描末值推导其通路。运行次数、每次判断的值、是否跳出或提前返回须由实际执行轨迹确认。编辑器不证明循环终止，验证时应覆盖边界值和退出条件。

## Python 接口

`analyze` 和 `apply_edit` 只处理字符串，不读写项目文件，不编译，也不连接设备。下面的示例切换电机示例中 `MOTOR` 网络的第一个触点，打印新语句而不改动原文件。

```python
from pathlib import Path
from plc_idf.edit_model import analyze, apply_edit

source = Path("examples/open_linux/motor/main.st").read_text(encoding="utf-8")
graph = analyze(source)
motor = next(n for n in graph["networks"] if n["target"] == "MOTOR")
draft = apply_edit(source, {
    "source_sha256": graph["source_sha256"],
    "op": "toggle",
    "network": motor["id"],
    "path": 0,
    "contact": 0,
})
print(analyze(draft)["networks"][motor["id"]]["text"])
```

`analyze(source)` 返回可序列化对象。顶层包含 `networks`、`warnings`、逐行名称引用 `references`、声明类型 `types`、可写标量候选 `writable`、`can_insert` 和所传文本的 UTF-8 摘要 `source_sha256`。变量名按 IEC 规则统一为大写。可写候选排除 `VAR_INPUT` 和常量。仅靠源码无法识别项目清单另行指定的输入映射。

每个网络包含原始语句 `text`、`kind`、`target`、`rhs`、`guard` 与操作许可。行号 `line`、`end_line`、`guard_line` 从 1 开始。`start`、`end` 是 Python 字符串中从 0 开始的 Unicode 字符位置，`source[start:end]` 可取回原文。网络、控制层级、分支、触点索引也从 0 开始。修改完成后须从新的分析结果获取索引。

`controls` 按由外到内的顺序保存每个控制区域的 `kind`、显示文本 `text`、起止字符位置与行号、`fields`。分支区域从分支头开始，到最后一条所属语句为止。循环范围包含结束标记。`fields` 中每项的 `key`、`label`、`value`、`editable`、行号与字符位置标识独立编辑点。共享 `CASE` 选择表达式的位置可以早于当前分支。隐式步长的 `implicit` 为真，零宽位置表示插入点。跳转网络的 `kind` 为 `jump`，`target` 为 `EXIT` 或 `RETURN`，`jump_options` 列出当前层级可用的跳转。

`paths` 为可编辑的直接路径，外层并联、内层串联。触点带有 `variable`、`negated` 和原文位置，比较触点另有 `left`、`op`、`right`。`supply_paths` 表示直接路径的供电前提，计入外围条件和较早分支的排除条件。`effective_paths` 则包含供电前提和直接路径。`[]` 表示恒断，`[[]]` 表示直通，`null` 表示未推导。读后又写的触点标记 `before_write`，扫描末值不能证明该次读取的值。条件路径仅反映源码结构，执行证据以真实运行采样为准。

`apply_edit(source, edit)` 接收一次操作，返回修改后的完整 ST 文本。建议同时传入 `source_sha256` 以拒绝过期草稿。失败时抛出 `ValueError`。

| `op` | 除 `network` 外的参数 | 作用 |
| --- | --- | --- |
| `toggle` | `path`、`contact` | 翻转所选触点 |
| `replace`、`series` | `path`、`contact`、`value` | 替换所选触点或在其后串联布尔表达式 |
| `parallel` | `value` | 并联一条新支路 |
| `remove` | `path`、`contact` | 删除所选触点，并移除空支路 |
| `target` | `value` | 只改当前语句的写入目标，保留声明和其他引用 |
| `rhs`、`guard` | `value` | 修改右侧表达式或分支条件，无独立条件时用新 IF 包裹当前语句 |
| `coil` | `value` 取 `set` 或 `reset` | 切换置位、复位，或把普通线圈改成条件置位、复位 |
| `pin` | `pin`、`value` | 修改或添加功能块引脚参数 |
| `control` | `level`、`field`、`value` | 改动 `controls[level]` 中键名等于 `field` 的控制字段，例如 `field="labels"`、`value="1, 4..5"` |
| `wrap` | `kind`、`fields`、`source_sha256`，可选 `last` | 为从 `network` 到 `last` 的连续同层网络添加一层控制结构，包含两端，默认只处理当前网络 |
| `jump` | `value` | 改用当前网络 `jump_options` 允许的跳转关键字 |
| `rename_label` | `value` | 修改 `label` 名和引用它的所有跳转，作用域为当前程序单元 |
| `redirect` | `value` | 将一条 `goto` 引向已有标签，`destination` 返回目标网络编号 |
| `island` | `value`、`source_sha256` | 替换 `kind="st"` 的完整 ST 片段，可生成多条网络。必传当前源码摘要 |
| `insert` | `value` | 插入完整赋值、调用、标签、合法跳转或单分支 IF。空程序使用 `network=-1`。先插入 `Done:` 再插入 `JMP Done;`，详见[跳转检查](JUMPS.md) |
| `delete` | 无 | 删除当前语句 |
| `up`、`down`、`move` | `move` 另传目标索引 `to` | 同层相邻交换或移动到目标位置 |

`wrap_last` 是可选范围的最后一个网络编号，`wrap_end` 是该网络含尾注的结束字符偏移。不可选时为 `null`。`wrap` 的 `kind` 为 `IF`、`WHILE` 或 `REPEAT` 时，`fields` 传 `condition`，其中 `REPEAT` 传退出条件。`CASE` 传 `selector` 和 `labels`。`FOR` 传 `counter`、`from`、`to` 和可选的 `by`。字段值使用 ST 文本。图形操作重新核对范围内外的语句和控制层级，保留原语句顺序。参见[在图上新建分支与循环](EDIT.md#在图上新建分支与循环)。

图形编辑限 128 KiB 源码、128 个网络、16 层控制结构嵌套、每个 `CASE` 最多 64 个单值或区间。图形展开另有数量限制。普通字段最长 2048 个字符，不接受指令、字符串或注释。`island` 允许语句内的字符串和注释，替换内容须以分号结束，控制结构和括号须在片段中闭合，不能加入声明、配置或指令。编辑器重新核对片段外的语句位置、原文和控制层级。解析和类型检查覆盖受支持的子集，实际可编译性仍须通过目标编译器验证。

运行 `python -m pytest src/plc_idf/tests/test_edit_model.py` 可检查编辑语义。安装本地工具链后，测试还会实际编译电机、计数、模拟量和含自定义功能块的修改稿。嵌套分支和循环测试用 MatIEC 编译原稿、等价改写稿以及调整循环上界的版本，分别回放 18 帧输入，对比每帧输出。证据限于本地程序与这些场景。
