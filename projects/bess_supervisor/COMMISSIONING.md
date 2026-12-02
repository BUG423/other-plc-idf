# 正式设备接入前：工程量离线适配与邮箱帧预览

本工具在没有正式设备协议和接线资料时，先验证输入单位、基准、方向和控制器七输入范围，并生成待审阅的候选邮箱帧。它不连接设备、不解码设备寄存器、不计算控制策略、不下装应用，也不写回工程量命令。正式设备协议解码、设备倍率、实际接线与目标映射、Pcmd/Qcmd 到正式设备工程量的写回，须获得接口资料后另行实现和验收。

统一入口为 `plcidf bess prepare`，实现见 [commissioning.py](../../src/plc_idf/bess/commissioning.py)；原有模块入口继续可用。候选帧复用现有 [邮箱协议](MAILBOX_PROTOCOL.md) 的 `input_frame`，其 19 words 及 big-endian REAL32 编码是软件契约，未验证为正式设备寄存器布局。预览不包含目标 IP 或绝对寄存器起点。

## 输入与配置

JSON 固定七个数字键：`Vpu`、`Pline`、`Qline`、`loading`、`SOC`、`Pess`、`Qess`，禁止遗漏、多余字段、重复键、布尔数、NaN/Infinity 或超范围数。

**`Vpu` 在输入 JSON 中只是目标通道名，数值仍是 profile 声明单位的工程电压；例如输入 400 V，按 0.4 kV 基准转换后才得到 1 pu。不要把 400 V 直接交给原有接受 pu 的 `exercise --values`。**

复制 [commissioning.example.toml](config/commissioning.example.toml) 到本地运行目录后，依据真实接口资料填写。模板故意全部使用 `TBD`，运行时会逐项报告待配置字段，不会给正式设备提供默认基准或方向。

| 通道 | 需要配置 | 支持单位 |
| --- | --- | --- |
| Vpu | `unit` 为输入电压单位；`base` 为正电压基准，单位由 `base_unit` 声明 | V、kV |
| Pline / Pess | 输入 `unit`、正基准 `base` 及 `base_unit`、方向三字段 | W、kW、MW |
| Qline / Qess | 输入 `unit`、正基准 `base` 及 `base_unit`、方向三字段 | var、kvar、Mvar |
| loading / SOC | 必须明确 `unit`，不设置功率基准或符号 | ratio、percent |

单位区分大小写。输入和基准单位可以不同，但必须属于同一量纲。电压/功率转换为 `输入 × 输入单位SI系数 ÷ (base × 基准单位SI系数)`；P/Q 再乘 `sign`。四路 P/Q 分别设置 `sign = 1`（保持源数符号）或 `sign = -1`（翻转源数符号），同时填写 `source_positive` 和 `controller_positive` 的正方向描述。功率基准四路独立设置，不从额定电流、额定视在功率或另一通道自动推算；四路基准必须与原控制器定义的同一套标幺体系/参考基准一致，并依据设备资料核对，不能各取设备额定值任意归一化。声明方向不能替代现场核对，线路方向也不能依据设备名称猜测。

比例输入保持数值；百分数输入除以 100。`loading=110 percent` 得到 1.1，`SOC=60 percent` 得到 0.6。不会取绝对值或限幅以掩盖单位/方向错误。转换结果沿用现有输入范围：Vpu 0.5–1.5，Pline/Qline ±2.5，loading 0–2，SOC 0–1，Pess/Qess ±1。

## 仅软件演示

以下假设仅演示数学换算，**不是正式设备参数或接线约定**。可将它们填入本地模板副本以检查软件：Vpu 的输入单位 V、基准 0.4 kV；四路功率输入单位分别 kW/kvar、基准分别 1 MW/1 Mvar；四路 `sign=1`，并将两个正方向说明都填为“软件示例的相同正方向”；loading/SOC 使用 percent。

JSON 示例：

```json
{"Vpu":400,"Pline":500,"Qline":200,"loading":110,"SOC":60,"Pess":100,"Qess":-100}
```

上述纯数学示例得到七个 pu 输入 `1, 0.5, 0.2, 1.1, 0.6, 0.1, -0.1`。profile 与 JSON 可以放在根目录已忽略的 `.plcidf/bess_supervisor/<UTC-run-id>/` 内。实际文件就绪后，在仓库根目录运行：

```bash
plcidf bess prepare \
  --profile ".plcidf/bess_supervisor/<UTC-run-id>/commissioning.toml" \
  --input ".plcidf/bess_supervisor/<UTC-run-id>/measurements.json" \
  --sequence 1 \
  --output ".plcidf/bess_supervisor/<UTC-run-id>/preview.json"
```

将 `<UTC-run-id>` 替换成实际目录名。完成仓库安装后可直接使用 `plcidf`；开发环境也可用 `PYTHONPATH=src .venv/bin/python -m plc_idf.bess.commissioning` 替换命令中的 `plcidf bess prepare`。默认 `enable=false`；`--enable`、`--reset`、`--invalid` 只改变预览帧标志。没有执行选项。序号须为正 DINT；离线工具不维护真实在途帧状态，不能因此认定某序号可以在目标会话中重用。

输出含原始工程输入、完整转换规则、pu 输入、19-word 候选帧、profile/输入文件/适配器源码 SHA-256、预览 UTC 时间、已知 provenance 和应用状态 `not-performed`。`--output` 可选，保存的 UTF-8 JSON 与标准输出一致；它不能覆盖本次配置或输入文件，包括符号/硬链接别名。配置无效时不生成结果文件；结果路径无法写入时返回非零且不打印成功 JSON。预览时间不是采样时间；输入来源、时效和同一快照原子性仍未核实。

PLC-IDF 全局 `--config` 与本工具的 `--profile` 分开。`plcidf --config bridge.toml bess prepare ...` 不会把桥接配置当作工程量规则。需要查看已运行 PLC 的策略时，使用 [邮箱只读观测](MAILBOX_PROTOCOL.md#只读观测)，无需注入输入帧。

可选 `[provenance]` 只接收 `source_sha256`、`build_id`、`deployment_id`、`target_identity` 安全元数据标签。未知值省略并输出 `null`，不得用预览成功推断构建、部署或身份已认证；配置不存令牌或凭据。正式接入必须另行关联已知源码、构建、部署候选及目标身份，并核对工程量与下游写回方向。

## 离线验证

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q src/plc_idf/tests/test_bess_commissioning.py
```

测试覆盖支持单位、独立 P/Q 符号、百分数/比例、遗漏配置、非有限值/范围、默认禁用帧、文件哈希和禁止 socket。结果仅证明软件转换/预览，不是目标编译或真机验收。
