# PC 测量输入与 PLC 策略输出邮箱候选

本工程把 [PLC 邮箱正文](../../../../plc/easy521/FB_BESS_Mailbox_body.st)与原 Easy521 控制器合成完整、可编译的 ST 程序。它验证内存中的发布时序；真实 Easy521 D 地址、Modbus 服务绑定和以太网端口仍须独立确认。

```bash
python3 plc/easy521/tests/build_mailbox_open_linux.py --check
PYTHONPATH=src python3 -m plc_idf.cli verify examples/open_linux/bess_supervisor/mailbox \
  --toolchain-dir "$HOME/.cache/plcidf/matiec" --json
```

输入合同为正数递增的开始帧号、flags、七个 REAL 和结束帧号，共 19 个寄存器；输出为发布开始帧号、已消费输入帧号、flags、Pcmd、Qcmd、mode 和发布结束帧号，共 12 个寄存器。这里列的是逻辑合同，没有分配真实寄存器地址。输入 flags 为 enable=1、reset=2、valid=4；输出 flags 为 ready=1、output-valid=2。完整寄存器合同见 [项目协议文档](../../../../projects/bess_supervisor/MAILBOX_PROTOCOL.md)。

PC 每次只提交一帧，等待相同消费帧号的有效输出后继续。只有开始/结束帧号相等且大于上一帧号，PLC 才复制七个测量。重复序号或尚未提交的半帧不会更新保持数据。帧号不支持会话内回绕，重新连接不得自行重置为 1。

控制器每 5 ms 执行一次，测量可按 20 ms 更新并在中间保持。`TIMEOUT_SCANS` 默认为 20，即 100 ms；接受扫描 age=0，在 age≥20 时失效并输出零。参数为 4 时，精确在 20 ms 边界失效。初次有效、失联恢复或范围失效恢复后，第一扫描先复位核心，第二扫描才发布有效控制结果。reset 标记只在新帧接受时触发一次。

协议接入方必须保证输入块原子提交，或明确按 begin→测量→end 的顺序发布；PLC 输出也必须在读服务中保持有序可见。开始/结束标记不能自行证明未知 Modbus 服务实现的原子性。本地扫描测试不覆盖真实网络并发、I/O 映射和设备内存模型。
