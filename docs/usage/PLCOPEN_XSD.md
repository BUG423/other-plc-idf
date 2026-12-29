# 用 PLCopen 官方 XSD 离线检查导出文件

可用 [PLCopen TC6 2.01 原始模式压缩包](https://www.plcopen.org/download_file/force/d397ab98-6a21-47d5-9fb1-37da9e94ef34/342/) 进行独立校验。[官方目录](https://www.plcopen.org/downloads/) 中的名称是 “PLCopen XML version 2.01 xsd file”。取出原始文件 `tc6_xml_v201.xsd`，保留字节和换行符。SDK 不分发第三方模式文件，也不会在运行时下载或加载它。

| 文件 | SHA-256 |
| --- | --- |
| 官方 ZIP | `2e412f478a21fdedaf758cb7da19e333bcbf95e30b56ee24293f09dc32244b99` |
| 解压后的 XSD | `591b92ba65018a77c32ab9e606abf27bd810cb1f7761d972a85689531c51e20f` |

从仓库根目录运行，指定本地 XSD 路径。只有开发者检查需要带 XML Schema 支持的 `xmllint`。校验工具先核对模式哈希，再禁用网络解析。

```sh
python tools/check_plcopen_xsd.py --schema /path/to/tc6_xml_v201.xsd
python tools/check_plcopen_xsd.py --schema /path/to/tc6_xml_v201.xsd program.ld.xml
```

省略 `--schema` 时读取本地 `.plcidf/TC6_XML_V201.xsd`。指定 XML 时只检查给出的文件。省略 XML 时，工具在内存中生成并检查下列样例。检查不编译程序，不访问设备。

| 报告中的 `checked` 项 | 覆盖内容 |
| --- | --- |
| `boolean`、`extended` | 布尔网络、扩展置位和复位 |
| `typed-blocks`、`typed-numbers` | 电机定时器、数值计算 |
| `structured-flow`、`multi-pou` | 带数组与跳转的 `structured` 示例、自定义函数与功能块 |
| `recursive-functions` | 两个函数互相调用，均有单独的返回分支 |
| `recurrence`、`recurrence-loops` | 整数阶乘的递归调用图及改写为两段循环后的 LD |
| `inserted-call` | 从梯形图新增功能块调用并连接双向引脚 |
| `var-in-out` | `VAR_IN_OUT` 接口、功能块双向引脚和实参连接 |
| `cross-jumps` | 前向跳过、多个入口与向后跳转 |
| `vendor-prototypes` | 带命名空间的[虚构外部函数、功能块与过程](VENDOR.md)，含读写引脚 |

可用 `python -m pytest src/plc_idf/tests/test_plcopen_xsd.py` 检查样例和故意移除母线引脚属性的反例。若本地缺少模式文件或工具，独立模式测试跳过，母线结构测试仍执行。

[PLCopen 模式说明](https://www.plcopen.org/download_file/force/5087ac70-cfa8-4ff6-ae33-ae67a71fd0b2/342/) 中的 `ldObjects` 规定左母线输出点必须有 `formalParameter` 字符串。SDK 各模式均为单个未命名的母线输出显式写入空字符串。普通触点和线圈的输出点没有该属性。

## 声明往返检查

控制流导出的声明直接使用 `types/dataTypes` 和 `pou/interface`。支持命名结构体、命名或内联数组、已声明的自定义类型引用以及标准功能块实例。类型按定义顺序解析，不接受递归或前向引用。数组上下界必须是整数常量，最多八维，声明展开受编辑器的 4096 项限制。

标量声明支持 `BOOL`、`SINT`、`USINT`、`INT`、`UINT`、`DINT`、`UDINT`、`BYTE`、`WORD`、`DWORD`、`REAL`、`LREAL`、`TIME`。保存简单标量初值和结构体成员的标量默认值。时间初值限单单位、整毫秒。复合初值列表、任意初值表达式、厂商持久化扩展和不明确的存储属性会被拒绝。保留 `RETAIN`、`NON_RETAIN` 和本地 `CONSTANT` 声明，不对掉电恢复作保证。本地运行器可用作外部输入输出的类型仍由项目接口契约限定。

`python -m pytest src/plc_idf/tests/test_plcopen_types.py` 检查声明与初值，含 XSD 验证和五次本地扫描。XSD 检查使用上面的本地模式文件，扫描测试需要已安装的 MatIEC 工具链。两者都可以独立跳过。

## 多程序单元往返检查

可在类型声明与单个周期 `PROGRAM` 之间定义最多 63 个 `FUNCTION` 和 `FUNCTION_BLOCK`。每个单元独立写入 `types/pous/pou`，分别带有接口和自己的 `body/LD`。函数通过 `interface/returnType` 声明单个标量结果，功能块实例通过 `type/derived` 引用。函数和功能块都需要 1 到 64 个标量输入，包含 `VAR_IN_OUT`。功能块允许最多 64 个额外标量输出。SVG 按单元排列，模型中各网络的 `pou` 字段区分所属单元。

转换器先读取函数签名，可表示自递归及互递归。递归组内每个函数须有绕过组内调用的结果路径。静态检查无法证明终止、栈空间或扫描耗时。功能块实例仍按声明顺序解析。拒绝递归组外的函数前向调用、单元重名、函数内部的功能块实例与保持限定符。仅最终程序支持显式内存接口方向或地址映射。

`interface/inOutVars` 声明读写参数，`block/inOutVariables` 连接双向引脚。每个实参必须绑定同类型、可写且位置明确的变量。导入时，转换器还会检查有序 LD 连接、实参冲突和跳转目标。这些约束独立于 XSD。可用 `python -m pytest src/plc_idf/tests/test_plcopen_inout.py src/plc_idf/tests/test_plcopen_jumps.py src/plc_idf/tests/test_plcopen_vendor.py` 测试图端编辑、错误输入和往返。

运行 `python -m pytest src/plc_idf/tests/test_plcopen_pous.py` 可检查声明和调用关系。安装本地 MatIEC 后，还会分别编译原始 ST 和导回 ST，针对自定义函数与功能块、嵌套功能块两组程序各比较连续六次扫描的接口值。

**验证范围**仅限实际送检的文件是否符合指定版本的模式。应用内的图连接及类型检查仍独立执行。XSD 不能证明扫描语义等价、厂商环境可编译、设备已下装或物理端子映射正确。
