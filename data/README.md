# 原始模型输入

本目录保存用户提供的原始模型，按原始字节读取，不在此写入导出函数、编译产物或运行日志。

| 文件 | 来源与当前用途 |
| --- | --- |
| [ieee33_bess_adaptiveys_R2022b.slx](ieee33_bess_adaptiveys_R2022b.slx) | 2026-12-02 新提供的模型；静态策略与接口核对的主要来源 |

当前模型 SHA-256：`829e870b793acd9cc83b1605c44e8d8b24caa2d6ddd76fc88f230d2ff63b32ee`。

旧模型按原位置保留在 [BESS models](../projects/bess_supervisor/models/README.md)。新旧文件独立记录，即使其中控制函数相同，也不合并或覆盖。模型名字/版本元数据不等于已经在相应 MATLAB 环境中执行。

无 MATLAB 的[静态检查与导出说明](../docs/usage/SLX_INSPECTION.md)、[来源审查](../docs/reports/SLX_CONTROL_AUDIT_2026-12-02.md)和[PLC 设计](../docs/architecture/BESS_PLC_DESIGN_2026-12-02.md)分别记录工具能力、控制内容与现场待验条件。派生数据存放 `.plcidf/model_audit/`。
