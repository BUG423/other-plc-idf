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

省略 `--schema` 时读取本地 `.plcidf/TC6_XML_V201.xsd`。未指定 XML 文件时，自动在内存中导出并检查布尔网络、扩展置位和复位、带定时器的电机程序和数值计算网络。指定 XML 时只检查给出的文件。检查不编译程序，不访问设备。可用 `python -m pytest src/plc_idf/tests/test_plcopen_xsd.py` 做回归测试。若本地缺少模式文件或工具，独立模式测试跳过，三个导出模式的结构测试仍执行。

[PLCopen 模式说明](https://www.plcopen.org/download_file/force/5087ac70-cfa8-4ff6-ae33-ae67a71fd0b2/342/) 中的 `ldObjects` 规定左母线输出点必须有 `formalParameter` 字符串。SDK 各模式均为单个未命名的母线输出显式写入空字符串。普通触点和线圈的输出点没有该属性。

**验证范围**仅限实际送检的文件是否符合指定版本的模式。应用内的图连接及类型检查仍独立执行。XSD 不能证明扫描语义等价、厂商环境可编译、设备已下装或物理端子映射正确。
