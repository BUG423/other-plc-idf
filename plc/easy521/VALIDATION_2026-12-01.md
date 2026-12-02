# BESS 控制器 WSL 实际 ST 编译与邮箱验收（2026-12-01）

本轮保留已有通用 ST、Easy521 LiteST、AutoShop 工程和历史设备记录，直接审计当前 `modbus_realtime.py` 的 `control()` 与参数表。原 Python 用户文件未修改。算法主体已存在并与当前参考一致，本轮补齐 PLC-IDF 实际编译执行工程、候选内存邮箱和完整算法 ARM 对象实验；没有把 PC mirror 运行描述为 PLC 运行。

## 结果与证据层级

| 检查 | 本轮结果 | 可支持的结论 |
| --- | --- | --- |
| `python3 plc/verify_reference.py` | 通过 | 参数与固定 Python 参考向量一致 |
| `python3 plc/tests/run_full_validation.py` | 16 项通过，含十万扫描差分 | 通用双精度 mirror 与参考一致 |
| `python3 plc/easy521/tests/run_easy521_validation.py` | 9 项通过，含十万单扫描/长序列 | REAL32 mirror 精度与行为验证 |
| `plcidf verify examples/open_linux/bess_supervisor` | 9 场景、34 断言通过 | 原 Easy521 正文实际 MatIEC→C→GCC 执行 |
| `run_compiled_validation.py` | 3128 扫描、90712 比较、20 状态，最大误差 0 | 实际 ST 执行与独立 REAL32 mirror 逐扫描一致 |
| `plcidf verify .../bess_supervisor/mailbox` | 7 场景、57 断言通过 | 新帧/半帧/保持/复位/范围拒绝/精确超时的内存时序 |
| `compile_controller_arm.py` | 实际生成 ARM ELF32 ET_REL 对象 | 完整算法可以在 WSL 由 Linux 工具编译为 ARM 对象 |
| 真实 Easy521 完整新应用下载与运行 | 未执行 | 当前不能声称新控制应用已部署或已收到真机策略反馈 |

固定 MatIEC commit 为 `3a41303bcb4e50403417bc39c63f88981d7d961e`。逐状态差分使用的 Easy521 原正文 SHA-256 为 `ff30aaec211fd1cdc43b3c499176542d918f75c554e5ab5b9bac0722e72dcdab`，诊断 ST SHA-256 为 `fa7c10dff60e2d867efdb079ee31fdeae0933000d556678b0cb35d53668d0b57`。相关本机报告统一索引为 `.plcidf/bess_supervisor/20261201T041703Z/evidence-index.json`；该私有目录不提交编译二进制。

## 本轮发现与修正

第一次实际 BESS 链接失败：固定 MatIEC `SQRT_REAL` 调用 `iec_lib_sqrt(double)`，本地 Linux 后端此前只有 `-lm`，未提供入口。已在 Linux runner 增加直接调用 `sqrt()` 的数学适配；不改变控制公式，也不推定 Easy521 数学 ABI 相同。初次失败保留在 `initial-link-failure.json`，修正后的成功保留在 `controller-verification.json`。新真实 ST 回归位于 `src/plc_idf/tests/test_bess_st_runtime.py`。

邮箱初版审查发现，公开 consumed-input-sequence 若在接收阶段先变更，可能在旧发布标记仍相等时与旧指令混合。最终正文使用私有 `diHeldInputSeq` 保存接受状态，公开帧号只在输出发布 begin/end 之间更新。变量表与生成工程同步更新，最终验收记录为 `mailbox-final-verification.json`。计龄在加法前检查 INT 上限，避免饱和时先溢出。

本轮维持 5 ms 任务语义与 20 ms 测量保持，未把通信帧频率代替控制扫描。低压和过载模式、正负功率、SOC 限制、无功饱和十扫描、恢复十扫描、辨识窗口、复位优先级、禁用/失效冻结均已覆盖。非有限输入由本地 replay 标量合同在执行前拒绝；这条主机检查不能替代目标通信层的验证。邮箱另以有界量程比较拒绝异常快照，目标 IEEE 行为仍需真机验收。

## ARM 对象与完整烧录的差距

`compile_controller_arm.py` 仅在 WSL 调用 MatIEC、Linux `clang-20` 和 `readelf`，不调用 Windows 编译器。对象导出私有 `PLCIDF_BESS_STEP`，算法代码 4508 字节，静态 instance 为 412 字节，另有 1 字节初始化标记；唯一未解析外部数学符号为 `iec_lib_sqrt`。readelf 显示 ARM little-endian ELF32 relocatable、Thumb-2、VFPv3、R9 未用、禁止非对齐访存，并要求 8 字节栈对齐。

这不是 Easy521 完整应用。现有 `compile_easy521_matiec_probe.py` 与 `bind_native_application.py` 只允许一个 `G_RBESS_PCMD` 外部 REAL 的无状态程序，明确拒绝 FB、本地持久变量和数学辅助调用。不能通过放宽检查就声称支持完整控制器。

完整原生部署仍需补齐并验证：

1. 19 输入/12 输出寄存器的实际 GVT/D 地址分配、Modbus 服务绑定和原子发布；现有单 Pcmd 地址不能代替此映射。
2. loader 对 `.bss/.data` 的分配、清零和重定位，412 字节实例的生命周期、暖/冷启动初始化时机，以及厂商 MAIN 入口桥接。
3. `iec_lib_sqrt(double)` 的目标实现与 AAPCS 调用/栈对齐，真实 5 ms MAIN 调度、中断 hook、看门狗与执行耗时。
4. 完整配置/符号/CRC 包装、备份恢复路径和真实下载后独立读回，再验证算法执行及以太网反馈。

第一次 ARM adapter 使用了错误的生成类型名并失败，原报告保留在 `arm-object/report.json`；修正版成功报告独立保存于 `arm-object-fixed/report.json`。离线对象仍保留 `downloadable=false`，不能交给现有下载链冒充完整应用。

## 可复现命令

```bash
python3 plc/easy521/tests/build_open_linux.py --check
python3 plc/easy521/tests/build_mailbox_open_linux.py --check
PYTHONPATH=src python3 -m plc_idf.cli verify examples/open_linux/bess_supervisor \
  --toolchain-dir "$HOME/.cache/plcidf/matiec" --json
PYTHONPATH=src python3 -m plc_idf.cli verify examples/open_linux/bess_supervisor/mailbox \
  --toolchain-dir "$HOME/.cache/plcidf/matiec" --json
mkdir -p .plcidf/bess_supervisor/NEW_RUN
python3 plc/easy521/tests/run_compiled_validation.py \
  --work-dir .plcidf/bess_supervisor/NEW_RUN/compiled-differential
python3 plc/easy521/tests/compile_controller_arm.py \
  --output-dir .plcidf/bess_supervisor/NEW_RUN/arm-object
```

最后两条的父目录须预先存在，输出目录须为新目录。它们不会连接设备，也不会触发应用下载、RUN/STOP 或固件替换。
