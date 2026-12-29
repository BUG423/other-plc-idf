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
- 已在主程序之前声明、使用受支持标量输入和输出的自定义功能块，也可编辑调用引脚。块内部实现保留原文。静态数组元素、结构体字段可以按名称选择，例如 `BITS[-1]`、`ITEM.READY`。动态下标和无法解析的声明请在 ST 中处理。
- 多条并联路径可能共用一个源码触点。例如 `A AND (B OR C)` 的两条路径都包含 `A`。单独修改其中一个 `A` 时，编辑器会在当前表达式内展开相应串并联结构，使另一路保持原逻辑。若展开会抹掉注释，操作将被拒绝。
- 拖动排序只能穿过同一执行层级内连续、可编辑且没有附带注释的语句。排序会改变扫描内的求值顺序。删除操作保留分支中的最后一条语句。删除最后一个触点时，须在表达式中明确选择 `TRUE` 或 `FALSE`。
- 循环、`CASE` 以及无法识别的调用等内容保留为只读 ST 片段。其他可识别的网络仍可编辑。遇到无法可靠确定边界的程序，请使用 ST 文本视图。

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

每个网络包含原始语句 `text`、`kind`、`target`、`rhs`、`guard` 与操作许可。行号 `line`、`end_line`、`guard_line` 从 1 开始。`start`、`end` 是 Python 字符串中从 0 开始的 Unicode 字符位置，`source[start:end]` 可取回原文。网络、分支、触点索引也从 0 开始。修改完成后须从新的分析结果获取索引。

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
| `insert` | `value` | 在当前语句后插入一条完整赋值、可识别的功能块调用或单分支 IF。空程序使用 `network=-1` |
| `delete` | 无 | 删除当前语句 |
| `up`、`down`、`move` | `move` 另传目标索引 `to` | 同层相邻交换或移动到目标位置 |

图形编辑限 128 KiB 源码、128 个网络、16 层条件嵌套。图形展开另有数量限制。新值最长 2048 个字符，图形操作不接受指令、字符串或注释。解析和类型检查覆盖受支持的子集，实际可编译性仍须通过目标编译器验证。运行 `python -m pytest src/plc_idf/tests/test_edit_model.py` 可检查编辑语义。已安装本地工具链时，还会实际编译电机、计数、模拟量和含自定义功能块的修改稿。
