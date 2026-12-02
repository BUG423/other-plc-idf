# 储能控制器的实际 ST 本地执行

本工程沿用 PLC-IDF 的 `open-linux` 工程格式，用 MatIEC→C→GCC 实际编译和执行 Easy521 REAL32 控制器。`main.st` 由 [Easy521 功能块正文](../../../plc/easy521/FB_BESS_AdaptiveSupervisor_Easy521_body.st)与变量表自动生成，控制语句保持原样。修改原正文后须重新生成；不要直接编辑生成文件。

```bash
python3 plc/easy521/tests/build_open_linux.py --check
PYTHONPATH=src python3 -m plc_idf.cli verify examples/open_linux/bess_supervisor \
  --toolchain-dir "$HOME/.cache/plcidf/matiec" --json
```

任务周期为 **5 ms**。七个电气输入和 P/Q 指令使用标幺值，SOC 为 0～1。`ENABLE`、`RESET`、`INPUT_VALID` 初始均为 FALSE，全部变量不保持；同步复位优先于禁用及测量失效，后两者将指令清零并冻结控制状态。`READY` 只表示已初始化。通信层必须在完整同帧数据发布后置有效位，并在断线、超时、非有限数或量程异常时撤销有效位。

测量每 20 ms 更新时，本工程在其间保持测量并执行四次 5 ms 控制扫描。原 Python GUI 的 `root.after(20, ...)` 是另一种调用频率，不能据此把 10 次锁存/恢复直接称作 50 ms。当前 PLC 逻辑按 5 ms 定义：10 次扫描对应 50 ms。

九个独立场景覆盖正常、低压、正向/反向过载、SOC 闭锁、无功锁存、连续恢复和复位优先级。进一步的真实编译逐状态差分：

```bash
# 需要已有 REAL32 mirror 使用的 numpy；work-dir 必须是新目录。
mkdir -p .plcidf/bess_supervisor/NEW_RUN
python3 plc/easy521/tests/run_compiled_validation.py \
  --work-dir .plcidf/bess_supervisor/NEW_RUN/compiled-differential
```

该脚本比较实际 ST 执行结果与独立 REAL32 mirror 的全部 20 维状态，保留源码、构建和可执行文件身份。它不启动 Tkinter，不运行 Python 控制器替代 ST，也不访问设备。

PC 经网口发送测量并读取 PLC 策略的候选时序见 [mailbox 工程](mailbox/README.md)。本目录的 Linux ELF 可用于本地验证，Easy521 完整应用下装和真机时序另行验收；参见 [2026-12-01 验证记录](../../../plc/easy521/VALIDATION_2026-12-01.md)。
