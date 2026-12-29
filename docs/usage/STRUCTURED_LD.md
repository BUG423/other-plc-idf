# PLC-IDF 结构化梯形图交换

`plcidf.structured-ld.v1` 用 JSON 交换本地编辑器支持的 ST 控制结构、梯形图网络和语句顺序。它是 PLC-IDF 自有格式。使用 PLCopen LD 工具时应选择相应的 XML 导入导出。原生图的读写只转换内存中的数据，编译、运行验证和下装属于独立步骤。

## 从源码导出，修改网络，生成 ST

以下代码在 SDK 根目录运行。直接读取 UTF-8 字节可以保留原文件的换行符。示例先核对无修改的往返，再把装箱循环的上界从 3 改为 2，打印修改后的草稿。

```python
import json
from pathlib import Path
from plc_idf.structured_ld import export_graph, import_graph

original = Path("examples/open_linux/structured/main.st").read_bytes()
graph = export_graph(original.decode("utf-8"))
saved = json.dumps(graph, ensure_ascii=False, indent=2)
loaded = json.loads(saved)
assert import_graph(loaded).encode("utf-8") == original

loop = next(c for c in loaded["controls"] if c["kind"] == "FOR")
loop["fields"]["to"] = "2"
draft = import_graph(loaded)
print(draft)
```

`export_graph(source: str) -> dict` 返回可序列化的图，`import_graph(graph: dict) -> str` 从图生成完整 ST。两者遇到不支持的结构、越界或格式错误时抛出 `ValueError`。导入外部 JSON 时仍要审阅生成的 ST、声明和配置，再执行本地编译与场景验证。

## 字段和语义

| 字段 | 内容 |
| --- | --- |
| `schema` | 固定为 `plcidf.structured-ld.v1` |
| `prefix`、`suffix` | 程序体前后的原始片段，包括前置类型和函数块定义、程序声明、变量声明以及任务配置 |
| `networks` | 按源码顺序编号的赋值、功能块调用、跳转或明确标记的 ST 语句 |
| `controls` | 独立的控制区域。每个节点有 `kind`、`fields` 和 `parent` |
| `flow` | 顺序装配表，按引用输出各网络、控制字段和 IEC 结构标记。每条记录最后一项为随后的空白和注释 |

网络与控制节点的索引均从 0 开始。`parent` 指向直接所属的控制节点，最外层为 `null`。一个 `CASE` 的所有分支共享一个选择表达式。循环体保存一次，跳转保留实际执行次序，不展开扫描或推测执行次数。

- `coil`、`set`、`reset`、`move` 使用 `target` 和 `rhs` 生成赋值。布尔条件和计算表达式按 IEC ST 拼写保存，例如 `TRAY[IDX]`、`MAX(PEAK_G, TRAY[IDX])`。分支内写入布尔常量时，`TRUE` 对应 `set`，`FALSE` 对应 `reset`。改变赋值类别须同步修改 `kind`。
- `block` 用 `target` 选择实例，`block` 表示声明类型，`pins` 和 `outputs` 分别保存输入实参和输出映射。键名为大写，引脚顺序和原始拼写见 `order`。`positional` 表示位置参数。修改电机示例中的延时可以直接赋值 `timer["pins"]["PT"] = "T#80ms"`。
- `jump` 使用 `target` 保存 `RETURN` 或循环中的 `EXIT`。`st` 只存储无法识别的单条语句原文。每条网络的 `gaps` 只保存标记之间的空白和注释，赋值符、实参分隔符和分号由网络本身生成。
- `IF`、`ELSIF`、`WHILE`、`REPEAT` 的 `fields.condition` 保存判断式。`REPEAT` 在循环体之后检查退出条件。`CASE` 的 `selector` 与 `MATCH` 的 `labels` 分别表示选择表达式和分支标签。`DEFAULT` 与 `ELSE` 没有单独条件。`FOR` 使用 `counter`、`from`、`to`，原文显式指定步长时还有 `by`。
- `flow` 的三种记录为 `["network", 网络索引, 间隔]`、`["field", 控制索引, 字段名, 间隔]`、`["syntax", IEC关键字或定界符, 间隔]`。控制条件、实参和赋值均从相应节点读取。修改现有字段值时不需要调整索引或字符位置。

## 边界和验证

支持一段语句或单个 `PROGRAM`，源码上限 128 KiB，最多 128 个网络、16 层控制结构，另有限定的表达式和路径展开容量。JSON 紧凑编码最多 1 MiB，嵌套深度和元素数也有限制。导入时从图元生成 ST 后重新解析，核对所有字段、节点归属、引脚顺序和语句边界。无法确认边界、未知元数据、在表达式中加入其他语句、越过分支或错误的节点引用都会被拒绝。此检查不证明 ST 可编译、循环可终止或外部文件可信。

运行 `python -m pytest src/plc_idf/tests/test_structured_ld.py` 检查示例、换行与注释保留、外部修改和错误输入。安装本地 MatIEC 工具链后，还会分别编译装箱示例原稿、JSON 往返稿和修改循环上界的版本，按 5 种模式和正反两种取件顺序回放 10 帧。测试仅覆盖本地运行结果。
