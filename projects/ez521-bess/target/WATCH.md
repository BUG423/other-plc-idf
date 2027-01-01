# 本工程只读接口监看

适用范围是 macOS 上 Easy521 joint native MAIN v2、v3 和 v4 共用的发布区。SDK 的接口监看沿用四次固定读取。需要设备型号、扩展卡及 v4 的 ST 目录和退出值时使用[在线调试窗口](../demo/DEBUG.md)。离线验证覆盖了预览、模拟报文、SDK 适配器入口和监看数据校验。**v3 和 v4 尚未完成真机验证。**

在 SDK 根目录预览请求。预览不加载适配器，也不触发设备发现。

```sh
plcidf -C projects/ez521-bess watch --interfaces --json
```

只有需要采集真实读数时才运行下一条命令。使用前确认本机只有一台目标设备并且串口没有其他监控器占用。打开命令打印的本机地址，按 Ctrl+C 停止。停止监看不影响 PLC 主循环。

```sh
plcidf -C projects/ez521-bess watch --interfaces --execute --sample-ms 500 --timeout 12
```

本地 `target/adapter.py` 仅实现显式选择接口模式的 `monitor`。SDK 生成 `watch_interfaces=true` 和 `watch_session`。每次调用读取一份快照。它不调用 CPU 命令、不写 PLC、不下装、不重试、不写运行记录，现有唯一 CSV 保持不变。清单还声明了 `build`、`flash`、`run`、`stop` 和 `doctor`，这些历史入口在当前适配器中均返回不支持。SDK 清单预览成功不能证明对应操作可执行。

## 如何理解读数

监看仅展示已发布的接口。USB 设备型号和内存版本匹配，仍无法验证设备唯一身份、运行镜像或 ST 对应关系。样本的 `source_sha256` 为 `null`，不把读数叠加到 ST 或梯形图。会话号只标识主机观察窗口，PLC 可能在两次观察之间重启。

| 字段 | 含义 |
| --- | --- |
| `LAST_VOLTAGE_PU`、`LAST_LINE_P_PU`、`LAST_LINE_Q_PU`、`LAST_LOADING_PU` | 最近一次可匹配计算使用的四个标幺量 |
| `SOC_RATIO`、`FEEDBACK_P_PU`、`FEEDBACK_Q_PU`、`FEEDBACK_ESTIMATED` | SOC 比例与计算使用的反馈量。估算标志为真时反馈来自估算 |
| `PREVIOUS_ACK_P_PU`、`PREVIOUS_ACK_Q_PU`、`DECISION_DT_S` | 计算使用的历史已确认指令与标称间隔，单位为秒 |
| `OPTIMIZER_*_PU`、`SOLVER_STATUS`、`CALCULATED_*_PU`、`SAFETY_STATUS` | 优化候选、安全层计算结果及各自状态码。无效候选留空 |
| `SUBMITTED`、`P_OUTCOME`、`Q_OUTCOME`、`P_ACK`、`Q_ACK` | 前者表示提交给通信引擎，其余来自独立诊断快照，不能据此证明该候选已执行 |
| `TCP_CONNECTED`、`MB_STATE`、`ENGINE_ERROR`、`RAW_ERROR`、`FB_ERROR` | TCP 连接、事务状态及三个错误码，枚举见 `tools/bess_native_modbus_client.h` 和 `tools/monitor_device.py` |
| `GENERATION`、`COMPLETED_CYCLES`、`CONTEXT_MATCHED` | 读取代次、已完成周期数、计算上下文是否通过本次匹配 |

通信结果码 0 为未发送，1 为进行中，2 为已确认，3 为已拒绝，4 为未知。只有 2 和 3 分别映射 ACK 真与假，其他结果保留未知。真正的零值保留为零。通信确认无法证明实际功率变化。

## 数据边界与复验

- `tools/easy521_macos_usb.py` 的 SerialReads 在 macOS 发现单个匹配设备，发现超时 5 秒。四次固定 READ 共用 4 秒截止时间。请求限定为 `tools/easy521_memory_protocol.py` 的三种只读配置，响应须与请求匹配。
- 先检查 D2000..2003 的存储头，再按次序读 D220..251 诊断、D1000..1171 数据、D220..251 诊断。诊断使用 `tools/monitor_device.py` 的解码器。D1060..1099 使用 `tools/bess_joint_context.py` 校对本地 C 发布布局与有效位。USB 的 WORD 字节为小端，跨 WORD 的 32 位数按高 WORD 在先。
- 三次快照不原子。两次诊断须处于已连通的有效工作状态，计算发布号落在两者之间且读取代次一致，才显示计算上下文。初次计算前、等待连接、数据撕裂或跨代时相应值留空。诊断自身无效、版本不匹配、计数回退或读取超时时返回未知，不缓存上轮值。
- `scan_count` 为发布序号，`elapsed_ms` 为标称 5 毫秒扫描累计，`age_ms` 为主机本轮串口采集耗时。模型测量的真实年龄未知，界面轮询也可能跳过扫描。

离线复验在 SDK 根目录执行。测试替换设备发现与串口，仅使用内存模拟报文。

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -p no:cacheprovider projects/ez521-bess/tests/test_watch_interfaces.py
```
