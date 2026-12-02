# 不安装 MATLAB 的 SLX 静态检查

`plcidf model inspect` 在 Linux/WSL 中只读 ZIP/XML，提取内嵌 MATLAB Function 原文、系统/连线、配置、回调与外部引用。它不执行模型、回调或表达式，不启动 MATLAB，不连接 PLC。

```bash
plcidf model inspect data/ieee33_bess_adaptiveys_R2022b.slx --json
```

需要保存报告和三个函数的来源副本时，显式指定新的输出文件与目录：

```bash
plcidf model inspect data/ieee33_bess_adaptiveys_R2022b.slx \
  --output .plcidf/model_audit/manual-inspection/report.json \
  --extract-dir .plcidf/model_audit/manual-inspection/source
```

报告与提取目录必须是互不嵌套的新路径，不覆盖原模型或既有记录。导出的 `.m` 是 XML 解码后的原文，不执行、不自动修改语法；清单记录来源模型、ZIP 成员、XML 定位及每份文本的 SHA-256。`manifest.json` 最后写入，缺少它表示导出尚未完成。

JSON 包含 `source`、`members`、`matlab_functions`、`systems`、`blocks`、`configuration`、`callbacks`、`external_references` 和 `unresolved`。未计算的表达式、继承采样率和外部库引用保持未解析；**未解析不等于文件损坏或依赖必然缺失**。图中连线只按明确的包关系和 SID 解析，不按名字猜层级，不把静态连线当作运行结果。

当前有界读取支持 ZIP stored/deflate，限制压缩/展开体积、XML节点/深度及图/记录展开；拒绝重复/危险 ZIP 名称、加密、链接条目、DTD/实体、坏压缩流和不明确的图身份。超出当前支持范围应修正规则或补证，不用执行模型来绕过拒绝。

## 检查调度设置

以下演示现有 5 ms PLC 调用与 20 ms PC 测量更新之间的关系，数值不是现场推荐默认值：

```bash
plcidf bess timing-check \
  --task-ms 5 --measurement-ms 20 \
  --window-scans 10 --dwell-scans 10 --recover-scans 10 --timeout-scans 20
```

六项均必填，周期单位为毫秒。工具报告名义计数时长、连续判断首末跨度、理想更新比和 TTL 裕量风险，不改现有控制器推进方式。返回 `status=assessed` 仅表示已完成配置算术；WCET、抖动和完整闭环实测仍是 `null`，不会因为没有风险项就确认硬实时。

本次来源核对见[策略审查](../reports/SLX_CONTROL_AUDIT_2026-12-02.md)，职责、时序及现场待验项见[PLC 设计](../architecture/BESS_PLC_DESIGN_2026-12-02.md)。原始模型留在 [data](../../data/README.md)，派生输出统一放 `.plcidf/model_audit/`，不混入根目录或原始输入目录。
