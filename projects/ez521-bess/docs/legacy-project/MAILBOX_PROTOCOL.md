# PC 合成测量与 PLC 策略邮箱 v1

协议标识：`plcidf.bess-mailbox.v1`。本轮新增候选协议，用于 PC 注入七个合成测量、PLC 执行控制器、PC 读取控制结果。它与原 binary64 仿真机协议及简单 REAL32 表是三份不同契约。

**2026-12-01 真机补充：**下文保留协议设计阶段的待验表述。本台 Easy521 的部署 `20261201T060506Z-native-download` 已实际采用 D100–D118 输入、D200–D211 输出，39 个输入帧取得匹配反馈，见[最终验收](../../docs/management/BESS_NATIVE_HARDWARE_2026-12-01.md)。这一结果仅覆盖该设备和 native profile；正式设备接口、任意并发交错下的服务端原子性仍需分别验证。

PLC 逻辑来源：[FB_BESS_Mailbox_body.st](../../plc/easy521/FB_BESS_Mailbox_body.st) 与[变量表](../../plc/easy521/FB_BESS_Mailbox_variables.csv)；PC 编解码来源：[mailbox.py](../../src/plc_idf/bess/mailbox.py)。下列偏移是本次软件设计，尚未验证为真机 D 区地址或厂商服务端内存映射。

## 帧布局

每个 word 是一个 16 位 Modbus 保持寄存器；地址是 PDU 零基地址。DINT 为有符号 32 位，REAL 为 IEEE-754 binary32，均采用高字节/高 word 在前。所有测量和指令为 pu，SOC/负载率为比例值。

输入块共 19 words，绝对起点由实际部署的 `input_address` 给出。

| 相对 word 偏移 | 长度 | 字段 | 含义 |
| --- | --- | --- | --- |
| 0 | 2 | SeqBegin | 正数且严格递增的输入序号，1–2147483647 |
| 2 | 1 | Flags | enable=1、reset=2、snapshot-valid=4，可组合为 0–7 |
| 3 | 2 | Vpu | 0.5–1.5 |
| 5 | 2 | Pline | −2.5–2.5 |
| 7 | 2 | Qline | −2.5–2.5 |
| 9 | 2 | loading | 0–2 |
| 11 | 2 | SOC | 0–1 |
| 13 | 2 | Pess | −1–1 |
| 15 | 2 | Qess | −1–1 |
| 17 | 2 | SeqEnd | 等于 SeqBegin 后才是候选完整帧 |

输出块共 12 words，绝对起点由实际部署的 `output_address` 给出。

| 相对 word 偏移 | 长度 | 字段 | 含义 |
| --- | --- | --- | --- |
| 0 | 2 | PublishBegin | 正数发布序号 |
| 2 | 2 | ConsumedSeq | PLC 最近接受的输入序号 |
| 4 | 1 | Flags | ready=1、output-valid=2，可组合为 0–3 |
| 5 | 2 | Pcmd | 有功指令，约束 ±0.8 |
| 7 | 2 | Qcmd | 无功指令，约束 0–0.4 |
| 9 | 1 | Mode | 0 正常、1 低压、2 正向过载、3 反向过载 |
| 10 | 2 | PublishEnd | 等于 PublishBegin 才接受本次发布 |

邮箱输出包含 Pcmd/Qcmd/Mode，不包含全部辨识内部状态。灵敏度、耦合系数、置信度和扫描年龄另设观测映射后才能从真机采集；不能从 PC 期望值补写为设备反馈。

## 调用、复位与失效

PLC 每 5 ms 调用一次邮箱适配器。只接收 `SeqBegin=SeqEnd>ConsumedSeq` 的新帧；重复序号不会更新保持测量，不能作为心跳。PC 一次只保留一帧在途，看到对应的 ConsumedSeq 后再发送新序号。不支持实时会话接管或输入序号回绕，必须先明确建立新会话。

新帧接受扫描的年龄为 0。超时由 PLC 本地 `iTimeoutScans` 配置，默认 20，即名义 100 ms；`age>=20` 时清除有效位并使指令归零、辨识冻结。真实周期和网络调度另验。首次有效帧或失效后恢复的首个有效扫描先复位核心，下一个扫描才计算；PC 不能把复位扫描的零输出当成正常策略结果。

reset 位仅在新帧接受时形成一次脉冲。非法范围的帧会被消费但标记无效，恢复需重新初始化。禁用/无效/超时后的 PLC 内部零值不证明下游物理执行器已经停止。

服务端必须支持整块原子提交，或保证输入 `begin → 数据 → end` 的发布顺序。仅有相等的首尾序号不能证明真实 Modbus 服务端原子性；这一前提必须在目标接入时验证。PC 工具使用一次 FC16 写入 19 words；实际服务端如何提交到 PLC 变量仍未知。

## 工具使用

在仓库根目录预览一帧反向线路功率数据；模板仅使用回环地址，命令不建立连接、不写设备：

```bash
python3 tools/bess_modbus.py exercise \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --values 1 -1.2 .2 1.1 .6 0 0 --sequence 1 --enable
```

`--values` 顺序为 Vpu、Pline、Qline、loading、SOC、Pess、Qess。`--reset` 发起显式复位帧；具体启用/禁用/无效数据选项以 `exercise --help` 为准。

实际接入前，将配置复制到 `.plcidf/bess_supervisor/<UTC-run-id>/`，按本次已部署协议填写目标 IP、真实输入/输出起点、源码/构建/部署/目标来源。`mailbox.binding_verified=true` 是操作者对已部署映射的声明，不是自动验证。模板中的 100/200 只是软件回环地址。

显式 `--execute` 才发一次输入帧，随后有界只读轮询 PLC 输出；`--output PATH` 可保存 JSON 记录。超时覆盖整次操作，默认 3 s，无写重试、重连重放或故障后隐式归零。写入已经发起但没有得到匹配输出时结果保持 `unknown`。即使拿到正确格式输出，工具仍不自动认证 PLC 身份、CPU 模式、程序绑定或真实服务端原子性。

正常启用帧只有在 ready 和 output-valid 都为真时返回 `controller-feedback`。复位帧以序号已消费返回 `frame-consumed`，因为复位扫描可能在网络读回前已过去；禁用/无效帧还需观察无效位及 P/Q/Mode 都归零才返回 `frame-consumed`。这些状态描述收到的协议数据，仍保留设备/程序绑定未核实的范围。

## 只读观测

`plcidf bess observe` 独立读取输出邮箱，无需注入测量或已知待确认输入序号，不读取输入块，也不发送复位、归零、RUN/STOP 或任何写请求。它使用显式配置中的输出起点和既有 12-word 布局，避免用旧 D0–D18 monitor 表解释新应用。

先用回环示例预览读取计划，以下命令不建连接：

```bash
plcidf bess observe \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --samples 3 --interval 0.02 --preview
```

实际只读采集时，将 `--endpoint-config` 指向本次会话已核对的配置并移除 `--preview`；可用 `--output PATH` 保存与标准输出完全相同的 JSON。正常采集只有一条连接，最多读取 `--samples` 次（1–50，默认 1）；`--interval` 为响应后到下一次请求之间的主机等待秒数（0–0.5，默认 0.02），不代表 PLC 任务周期。连接、读取和等待共同受配置 `timeout_s` 的整次期限约束，不自动重试或重连。

每个样本保留原始 words、主机 UTC/单调时间及独立解码结果，输出 Pcmd/Qcmd、mode、ready、output-valid、发布序号和已消费序号。只读允许 `mailbox.binding_verified=false`，该字段仅是操作者声明，不会变成设备映射证明。只接受正发布序号、相等的首尾发布标记及非负消费序号；半帧、非法标志、超范围或非有限指令保留为 rejected，不能填入上一帧输出。传输失败立即结束，未完成采样数单独统计。

| status | 含义 |
| --- | --- |
| preview | 本地参数有效，尚未连接 |
| observed | 请求的全部样本均成功读取并通过单帧格式校验 |
| partial | 有合法样本，同时存在拒绝帧或未完成采集 |
| rejected | 已完成读取，但没有合法帧 |
| failed | 参数/传输失败，且没有合法样本 |

`ok=true` 仅对应 preview/observed，不是设备健康或现场验收结论。跨样本检查另列在 `cross_sample`：同发布序号却内容变化、未知发布计数回退、消费序号回退均明确标注；相同且未改变的发布只记录 unchanged，不能证明测量新鲜。ST 在发布计数达到 2147483646 后回到 1，匹配此边界仅标记 `matches_candidate_wrap_boundary`，不自行认定实际程序身份或设备重启。发布序号变化也不证明硬实时、快照原子性或真实过程响应。

观测器代码及软件回环测试见 [observe.py](../../src/plc_idf/bess/observe.py) 和 [test_bess_observe.py](../../src/plc_idf/tests/test_bess_observe.py)。本轮新增功能的验证属于离线/回环，真实设备成绩仍以对应日期报告为准。
