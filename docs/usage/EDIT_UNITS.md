# 按功能块实例查看和编辑

**选择实例决定查看哪一份状态。修改功能块定义会影响该类型的全部实例。** 图形编辑先生成完整 ST 草稿，保存和运行各自独立。切换实例不会调用 PLC，也不会改变控制策略或正在运行的程序。

## 两个同名变量如何区分

以[本机编译示例](../../src/plc_idf/tests/test_scan_trace.py)中的程序为例。MAIN 声明了 WRAP 和 SECOND，类型都是 WRAPPER。每个 WRAPPER 含有一个名为 EMBED 的 CHILD 实例。CHILD 使用独立的上升沿触发器 EDGE。

| 选择的实例 | 图中显示的触点 | 关联的扫描末值 | 编辑的源码 |
| --- | --- | --- | --- |
| WRAP.EMBED | EDGE.Q | WRAP.EMBED.EDGE.Q | CHILD 定义 |
| SECOND.EMBED | EDGE.Q | SECOND.EMBED.EDGE.Q | 同一份 CHILD 定义 |
| WRAP | EMBED.ANS | WRAP.EMBED.ANS | WRAPPER 定义 |

这两个 CHILD 的触发输入互为反相，第一次扫描时可以看到不同的输出。选择 SECOND.EMBED 并将 `ANS := EDGE.Q;` 的触点切换为常闭，会在共享定义中得到 `ANS := NOT EDGE.Q;`。下一次用修改后的源码构建并运行，两个实例都会采用这一逻辑，各自的触发器状态仍相互独立。

实例选择依赖 MAIN 中的类型声明和可解析的嵌套成员。可识别的[标量函数体](INSTRUCTIONS.md)可通过 `@函数名` 切换。函数没有独立的扫描末值，视图不会套用同名的主程序变量。未实例化的功能块定义、标准库功能块内部和无法绑定的接口不会作为独立编辑单元出现。采样缺失时保留未知。一次扫描内同一实例被多次调用时，扫描末值只能反映最后保留的状态。要检查执行顺序，请结合[本机语句跟踪](TRACE.md)。

## Python 接口

```python
from plc_idf.edit_units import analyze_unit, apply_unit_edit

# source 是整个 ST 草稿，包含 MAIN、功能块定义和配置。
main = analyze_unit(source)
print(main["units"])

view = analyze_unit(source, "SECOND.EMBED")
edit = {
    "op": "toggle",
    "network": 1,
    "path": 0,
    "contact": 0,
    "source_sha256": view["source_sha256"],
}
draft = apply_unit_edit(source, edit, unit=view["unit"])
```

- 空字符串选择默认程序，沿用[主程序编辑接口](EDIT_MODEL.md)。明确指定实例时，未解析的路径抛出 `ValueError`，不会自动将操作套用到主程序。
- `units` 的每个条目含实例路径 `id`、定义名 `name`、运行时键前缀 `prefix`，以及声明起止行 `line` 和 `end_line`。行号从 1 开始，包含结束行。多个实例可共享同一源码范围。当前实例路径记录在 `unit`。
- 编辑网络、`types` 和 `writable` 使用当前单元的局部名称。`references` 按完整源码行号排列，所选实例及其嵌套实例的引用使用完整路径。字符偏移以整份草稿的 Unicode 字符计数，从 0 开始，区间左闭右开。
- 功能块编辑要求提交完整草稿的 SHA-256。即使只在其他单元改了一行，也需要重新分析草稿。回写只替换选中的共享定义中的语句范围，保留声明、其余单元和原有换行。编辑完成后，按新草稿重新获取行号和哈希。
- 两个函数均不写文件、不构建、不操作设备。本地真实编译和双实例回放的检查见 [test_edit_units.py](../../src/plc_idf/tests/test_edit_units.py)。
