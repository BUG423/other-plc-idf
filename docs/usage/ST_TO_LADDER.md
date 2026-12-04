# ST 转梯形图

PLC-IDF 默认源码仍是 ST。当前新增离线转换入口，将明确受支持的 BOOL 组合逻辑导出为有串并联触点、常开/常闭触点和线圈的梯形图，供阅读和后续工具交换。

## 当前可运行的范围

支持 BOOL 赋值、`AND`、`OR`、`NOT`、括号、`TRUE/FALSE`；可输入完整 `PROGRAM`（仅 BOOL 声明）或赋值语句片段。变量名不区分大小写。多个互不依赖的输出可形成多条网络。

明确拒绝算术、比较、数组、函数/功能块调用、IF/循环、计时器、保持状态、自锁线圈以及赋值后又被其他网络读取的顺序逻辑，不静默改写。图形展开设有大小限制。

```bash
python -m plc_idf.ladder export examples/open_linux/boolean_ladder/main.st \
  --output-dir /tmp/plcidf-ladder-example
```

输出目录必须不存在，父目录须已存在。工具生成：

- `program.ld.xml`：使用 PLCopen TC6 2.01 命名空间的 LD 交换候选，包含变量、触点、线圈、连线和位置。
- `program.ld.svg`：可直接打开的梯形图预览，不是普通流程框图。
- `ladder.json`：范围、源码哈希及串并联逻辑模型。

转换不访问 PLC、不改 ST、不编译或烧录设备。XML 做内部结构检查（变量、连接、ID及无环），**尚未进行官方完整 XSD 验证，也未验收任何厂商编辑器导入/编译**。SVG 是阅读产物，不能当作可烧录应用。

独立验证：

```bash
python -m pytest src/plc_idf/tests/test_ladder.py
```

测试用穷举真值表对照 ST 表达式与导出的 XML 电流连接图，另检查不支持语法、指数展开、破损连线和禁止覆盖。

## 复杂控制器的图形化路线

复杂浮点计算、辨识、数组或优化算法不能承诺任意 ST 到 LD 的自动一比一转换。适合的后续路线是将算法保持为带明确输入/输出的 ST 功能块，再在 LD 主程序连接“采集 → 控制功能块 → 输出”的接口。该路线可以改善阅读，不把功能块内部算法冒充已经转换成触点逻辑。本次尚未实现功能块导入与厂商下装。

## 官方依据

[PLCopen FAQ](https://www.plcopen.org/standards/logic/iec-61131-3/faqs/) 明确指出，并不存在任意 IEC 语言之间都能转换的普遍承诺；限制子集才可能获得有限可移植性。[IEC 61131-10 官方介绍](https://www.plcopen.org/standards/logic/iec-61131-10/) 定义包含 ST、LD 等语言的 XML 交换格式，并不意味着每个消费工具都支持所有元素。

[CODESYS 的 LD/FBD 说明](https://content.helpme-codesys.com/en/CODESYS%20LD%20FBD/_ldfbd_start_page.html) 将触点/线圈式 LD 和功能块语言的能力分开说明；其 [ST Block](https://content.helpme-codesys.com/en/CODESYS%20Ladder/_ld_cmd_insert_structuredtextblock.html) 是在梯形图中包含 ST 的具体厂商功能，不能外推成所有 PLC 的兼容保证。本 SDK 不复制或附带需额外许可的标准 XSD。
