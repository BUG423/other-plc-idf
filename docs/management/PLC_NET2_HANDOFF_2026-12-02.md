# PLC NET2 自主控制和 USB 监控交接记录

交接日期：2026 年 12 月 2 日。适用工作区：`/home/zss/workspace/repo_governance_work/other-plc-idf`，分支为 `main`。

最终交付是 **PLC 经 NET2 主动读取仿真机，执行已有控制策略，再经 NET2 写回 P/Q；电脑仅通过 USB 烧录和监控**。目前已有完整应用、实际下装记录和 USB 诊断能力，最终自主读算写尚未通过真机验收。设备被其他人占用后已停止设备访问；本交接仅核查本地文件，不代表设备现在仍运行我们的程序。

接手先读本记录，再读[当前状态及完整候选哈希](../../projects/bess_supervisor/NET2_DELIVERY_STATUS_2026-12-02.json)和[交接文件清单](PLC_NET2_HANDOFF_2026-12-02.json)。不要从零重做模型解析、Python 转 ST、USB 下载协议或客户端框架。

## 固定需求和通信接口

| 项目 | 已确认约定 |
| --- | --- |
| PLC | 本台汇川 Easy521，用户称 EZ521；其他机型不沿用本机 ABI 结论 |
| 最终接线 | 仿真机接 PLC NET2，PLC USB 接电脑；NET1 不参与最终通信和监控 |
| Modbus 角色 | PLC 为 TCP 客户端，仿真机为服务端 |
| 仿真机端点 | `192.168.5.13:502`，Unit ID 为 1；旧值 `.135` 已纠正 |
| 读请求 | FC03，PDU 起始地址 0、数量 28；地址不是 40001 样式的显示编号 |
| 读数据顺序 | `Vpu, Pline, Qline, loading, SOC, Pess, Qess`，每项占 4 个寄存器 |
| 写请求 | 先 FC16 地址 28、数量 4 写 Pcmd，收到匹配 ACK 后再 FC16 地址 32、数量 4 写 Qcmd |
| 编码 | IEEE754 binary64，字节和寄存器均大端；策略内部沿用已实现的 REAL32 |
| 单位 | 沿用原模型 pu、SOC 和 loading 比率；不擅自解释为 kW、kvar 或百分数 |
| 控制策略 | 沿用原参数、20 维状态与模式切换；不修改原电路，不伪造 SOC |
| 构建和烧录 | WSL 原生 ST 编译、ARM 链接、完整应用 USB 下装；无需 Windows AutoShop 编译或用户手动执行 PowerShell |
| 环境限制 | 不安装 MATLAB，不替换系统固件；USB 主机自动准备可以调用已有 usbipd，和 Windows 编译是两回事 |

## 已完成和未完成的工作

| 内容 | 实际结果 | 接手动作 |
| --- | --- | --- |
| 模型及策略来源 | SLX 已静态审查；原 Python、ST 和参数已有对应实现 | 复用[模型审查](../reports/SLX_CONTROL_AUDIT_2026-12-02.md)、[技术框图](../architecture/BESS_CONTROL_TECHNICAL_OVERVIEW_2026-12-02.md)和已有 ST |
| WSL 完整应用构建与 USB 下装 | 多轮成功；18 文件传输、17 个可独立读取的应用和配置文件一致 | 复用现有 build/deploy；单个 ARM 对象不等于完整应用 |
| PLC 自主读取的早期阶段 | 固件内置只读主站曾将七个符合格式的数值更新至 D300；同时存在通信错误 | 这是阶段性读取证据，不能视作 rawTCP 客户端或持续闭环成功 |
| 原控制策略在 PLC 执行 | 既有邮箱程序已有真机结果；本轮早期 PC 搬运真实测量完成过一次计算和写回 | 保留成绩；最终版不得依赖 PC 搬运数据 |
| rawTCP 完整客户端首轮 | 已下装、独立读回并 RUN；在本地返回值门控处失败，未进入业务写 | 该旧版本不是后续要下装的修正版 |
| rawTCP 只读探针 | 已下装、17 文件一致；CONNECT 返回错误 111，CLOSE 随后返回 9；读代和业务写均为 0 | 与电脑物理直连的 502 拒绝连接一并定位服务；不要把 CLOSE 的 9 当成最初连接原因 |
| USB 诊断监控 | 新客户端诊断连续 10 帧有效，0 帧未知 | 直接复用观察器；这只证明诊断读取，不证明 10 个 Modbus 周期成功 |
| 修正后的单轮和连续版 | 已构建、封装并通过每份 123 项关联快照预检 | 尚未下装或真机验收；设备可用后继续剩余步骤 |
| 自主完整闭环 | 尚无本机 rawTCP 读成功、原 ST 提交和 P/Q 双 ACK 的完整证据 | 这才是剩余交付主线 |

最近已知 PLC 网络地址是 `192.168.5.88/24`、网关 `0.0.0.0`，MAC 为 `70:ca:4d:96:c9:f4`。它来自当时 USB 网络结构读回，不是永久 CPU 身份或当前状态。USB 当时为 Windows `6-3`、Linux `001:005`；重接后必须重新发现，不固定使用旧地址。

当次网络修改的快速轮询先返回 `unknown`；稍后的独立读取得到新 IP 和 `IPCommand=0`，没有重发网络写入。共同运行目录内的 `usb-network-change-to-5-88.json`、`usb-network-change-independent-observation.json` 和日期 correction 记录均保留，不能把原 unknown 覆盖成一次同步成功。

## 下午执行历程和未交付原因

以下为北京时间，详细证据和时间依据见[独立复盘](PLC_NET2_REVIEW_2026-12-02.json)。节点间隔不等于可核实的连续工时。

| 时间 | 已发生事项 | 当时能证明什么 |
| --- | --- | --- |
| 13:51 | 电脑固定物理源 `192.168.5.10` 成功读取仿真机七个 double | 当时服务及数据格式可用；不能推定后来一直可用 |
| 14:02 | PC 搬运一帧真实测量，已有 PLC 策略计算后由 PC 写回 | 计算链路试验；不满足 PLC 自主通信 |
| 14:49 至 14:59 | PLC 网络修改后读回确认；只读主站完整下装，D300 后见七值 | 有限自主读取支持证据，非完整闭环 |
| 15:14 至 15:18 | 修复 lld 调用名及 metadata 头文件顺序问题，完整 rawTCP ARM 构建成功 | 两项是本地集成返工，非设备原因 |
| 15:24 至 15:28 | 完整客户端下装、读回、RUN；返回值门控失败 | 文件已交付，应用运行验收失败 |
| 15:32 | 只读探针产生 CONNECT ErrorID 111、CLOSE ErrorID 9 | 本机功能块确实产生反馈，但未读到 Modbus 测量 |
| 15:36 | 电脑固定物理源连接 `192.168.5.13:502` 返回 ConnectionRefused 10061 | 与 PLC 的连接拒绝一致；当次无法继续读算写 |
| 随后 | 用户告知设备已被其他人占用 | 停止设备访问，转入本地准备和交接 |

耗时的主要可避免原因是：换线和改 IP 后未及时使旧连通证据失效并重新验证；将 Windows Simulator 返回 0 的参考直接作为当前 ARM 成功规则；构建器集成缺陷返工；反复采集已有邮箱结果，却未集中推进自主客户端。不能把三个小时全部归因于 502 服务，也不能把最后一次拒绝连接改写成“仿真机从来没读通过”。

## 可直接复用的代码

| 入口 | 职责和边界 |
| --- | --- |
| [原 Python](../../modbus_realtime.py) | 原控制函数、35 项参数、20 项初始状态；带 GUI，不能直接导入执行顶层 |
| [ST 工程](../../examples/open_linux/bess_supervisor/mailbox/main.st) | 当前构建使用的原控制策略和邮箱 FB；本轮没有重写算法 |
| [客户端 MAIN](../../tools/bess_native_client_main.c) | PLC 扫描调度、固定 D 区状态、控制适配、USB 发布 |
| [Modbus 引擎](../../tools/bess_native_modbus_client.c) | 严格 MBAP、七个 BE64、P/Q 分开写、ACK 校验及未知结果锁定 |
| [rawTCP HAL](../../tools/bess_native_raw_tcp_hal.c) | CONNECT、SEND、RECEIVE、CLOSE 功能块的非阻塞调用和状态检查 |
| [ST 适配器](../../tools/bess_native_client_control_adapter.c) | 调用真实 MatIEC 生成的 FB，不用 C 或 Python 镜像替代算法 |
| [metadata 生成器](../../tools/easy521_raw_tcp_bindings.py) | 四个原生调用与固定 D 区的参数映射；静态参考不自动等于当前 ARM 规范 |
| [构建器](../../tools/compile_bess_native_client_application.py) | 原 ST 经 MatIEC、Linux Clang 和 lld 生成完整应用候选所需对象 |
| [完整应用部署器](../../tools/bess_native_client_deploy.py) | 三种模式、来源和哈希关联检查、完整下装及独立读回 |
| [USB 诊断观察器](../../tools/observe_bess_native_client_usb.py) | 只读 D220 至 D251，报告读代、周期、P/Q 结果及错误 |
| [USB 输出观察器](../../tools/observe_bess_usb.py) | 只读 D200 至 D211，查看当时发布的 P/Q、模式和有效位 |
| [电脑端有限测试](../../tools/test_bess_simulator_live.py) | 可选的原 Python 读算写测试；不属于最终 PLC 控制路径 |

本机原生 wrapper 与 Windows 参考的返回值不同。新单轮和连续版必须显式选择 `--target-dispatch-return 1`，生产分支严格匹配所选值，仍由 Done、Busy、Error 和 Modbus ACK 判断通信结果。CONNECT 和 CLOSE 的返回 1 有动态观察，SEND 和 RECEIVE 的成功约定仍待真机验证。

**只读探针是诊断例外：它仍允许返回 0 或 1 继续观察，并且完全跳过控制提交。** 因此 flags 中的 `target_dispatch_return=1` 不能证明探针四个调用都返回 1。其 17 个应用和配置文件与上次真实读回逐字节相同；如果设备恢复后重新读回仍匹配，可以复用已有探针，不必为相同负载再次烧录。

不要以曾试过的固件内置 Modbus 主站配置代替最终写回引擎。最终候选的 `modbus.foid` 为精确空配置，避免背景主站另行重发业务写。

## 三份冻结候选和本地前提

以下路径相对于仓库根目录。共同父目录为：

```text
.plcidf/bess_supervisor/20261202T053854Z-net2-live-integration/
```

| 模式 | manifest 相对共同父目录的路径 | 每次 prepare、download、readback 的显式选择 | stprog SHA256 前 12 位 |
| --- | --- | --- | --- |
| 只读 | `ready-read-only-candidate/application-candidate.json` | `--read-only-probe --target-dispatch-return 1` | `371d7bb694f9` |
| 单轮 | `ready-single-cycle-candidate/application-candidate.json` | `--target-dispatch-return 1` | `dbc74c7cb981` |
| 持续 | `ready-continuous-candidate/application-candidate.json` | `--continuous --target-dispatch-return 1` | `d7005aa545bd` |

完整 manifest、构建报告及应用哈希见[当前状态 JSON](../../projects/bess_supervisor/NET2_DELIVERY_STATUS_2026-12-02.json)。三包各 18 个文件，当前本地预检各通过 123 项关联快照。候选中的 `device_accepted=false`、`device_executed=false`、`runtime_abi_verified=false` 和 `downloadable=false` 保留证据边界，不手工改成已验收。

当前是带大量未提交成果的原工作区。新增 C、ST、工具和文档中有未跟踪文件；`.plcidf/` 和 `.venv/` 被 Git 忽略。**仅复制 Git HEAD 或重新 clone 无法恢复本次全部代码和候选。** 保留当前工作区、本地运行目录及原输入；不要执行 `git clean`、`reset --hard` 或删除失败记录。厂商二进制、PDB、完整反汇编和系统镜像不提交仓库。

若原包预检通过，直接使用现有候选。只有来源变化或文件缺失时才重建，并新建输出目录，不修改旧包的哈希或跳过检查。必要本地前提为：

- 原 17 文件模板：`.plcidf/bess_supervisor/20261201T054554Z-usb-backup/baseline/`。
- 继承工程：`plc/easy521/autoshop/BESS_E521_DEV/`；它作为已有应用结构和对象输入，不要求启动 AutoShop。
- 已生成映射：共同父目录下 `raw-tcp-bindings-candidate-v2/` 的 `symbol.sym`、头文件及 `binding-map.json`；不要重新推测 D 地址。
- 已有 MatIEC：`/home/zss/.cache/plcidf/matiec`；Clang 和 lld 为 `/usr/bin/clang-20`、`/usr/bin/ld.lld-20`。
- metadata 原参考位于本地 `abi-research/korea-v410-extracted/app/`。SDK 仅供静态来源核查；不要运行厂商 PE 或把它当 ARM 固件验证。

候选还校验原始路径和工具内容。移动工作区、升级工具或修改被引用源码后，应按新路径重新构建和 prepare，不能通过手改 manifest 恢复旧预检。只读、单轮、持续三种配置以及默认返回 0 的旧配置不能混用。

## 设备恢复后的执行顺序

以下命令供接手执行者使用，不需要用户手动运行。设备明确可用之前，只执行不带 `--execute` 的本地预检。不要为了等待设备而自动轮询或重连。

### 本地核验

在原工作区为新证据创建独立目录：

```bash
cd /home/zss/workspace/repo_governance_work/other-plc-idf
BESS_SAVED_RUN=.plcidf/bess_supervisor/20261202T053854Z-net2-live-integration
BESS_RESUME_RUN=".plcidf/bess_supervisor/resume-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BESS_RESUME_RUN"
BESS_MANIFEST="$BESS_SAVED_RUN/ready-read-only-candidate/application-candidate.json"
BESS_MODE_ARGS=(--read-only-probe --target-dispatch-return 1)
```

```bash
.venv/bin/python tools/bess_native_client_deploy.py download \
  --manifest "$BESS_MANIFEST" --credential-hex 0000000000000000 \
  "${BESS_MODE_ARGS[@]}" --timeout-ms 1000 --session-timeout-s 90 \
  --output "$BESS_RESUME_RUN/read-only-preview.json"
```

期望 `ok=true`、`status=preview`、`device_access=false`、`checked_snapshot_count=123`。这不等于文件已写入 PLC。单轮和持续版通过替换 manifest 及对应模式参数核验。

### 获取当前设备和服务状态

确认仿真机接 PLC NET2、USB 接电脑，并确认仿真机模型及 Modbus 服务正在运行。USB 操作统一由一个执行者持有；监控与烧录不能同时进行。自动 USB 准备重新发现目标，不沿用旧 BUS 地址。

先读取当前诊断和原应用，检查是否存在未决 P/Q 写入。当前应用如被他人更换，D220 的旧布局不能直接当成有效状态。读取当前文件后与候选独立核对；旧报告不能代替这次观察。

若当前已是逐文件匹配的只读探针，并且没有未决业务写，可复用它进行一个明确的新诊断会话，无需重复下装相同文件。否则按下一节进行完整应用部署。只读阶段成功后才继续业务写。

若需临时电脑直连检查，使用固定物理源 `192.168.5.10`。曾出现来自 Meta TUN `198.18.0.1` 的假连接成功，且当时物理网卡断开；不得用它证明仿真机服务可用。不要为此改变最终 PLC 自主架构。

### 完整应用部署和核对

每一条是独立设备操作，必须检查上一条 JSON 结果后再继续，不能把下面命令无条件串成自动恢复脚本。所有输出路径使用新的名称。

先确认 STOP；仅在不存在未决业务写且已经取得设备使用权时执行：

```bash
.venv/bin/python tools/easy521_application_usb.py stop \
  --wait-state --wait-timeout-s 5 --session-timeout-s 10 --timeout-ms 1000 \
  --execute > "$BESS_RESUME_RUN/stop.json"
```

结果必须是 `ok=true`、`status=state-confirmed`、`last_observed_state=0`。再下装所选完整候选一次：

```bash
.venv/bin/python tools/bess_native_client_deploy.py download \
  --manifest "$BESS_MANIFEST" --credential-hex 0000000000000000 \
  "${BESS_MODE_ARGS[@]}" --timeout-ms 1000 --session-timeout-s 90 \
  --deployment-id "$BESS_RESUME_RUN" --execute \
  --output "$BESS_RESUME_RUN/download.json"
```

必须获得 `ok=true`、`status=transfer-acknowledged`，再独立读取 17 个应用和配置文件：

```bash
.venv/bin/python tools/bess_native_client_deploy.py readback \
  --manifest "$BESS_MANIFEST" --credential-hex 0000000000000000 \
  "${BESS_MODE_ARGS[@]}" --timeout-ms 1000 --session-timeout-s 90 \
  --readback-dir "$BESS_RESUME_RUN/independent-readback" --execute \
  --output "$BESS_RESUME_RUN/readback.json"
```

必须获得 `ok=true`、`status=file-verified`、`request_outcome=17-independent-files-equal`，再启动一次：

```bash
.venv/bin/python tools/easy521_application_usb.py run \
  --wait-state --wait-timeout-s 5 --session-timeout-s 10 --timeout-ms 1000 \
  --execute > "$BESS_RESUME_RUN/run.json"
```

必须获得 `ok=true`、`status=state-confirmed`、`last_observed_state=1`。CPU RUN 仍不等于策略读算写完成。随后用 USB 查看诊断：

```bash
.venv/bin/python tools/observe_bess_native_client_usb.py \
  --execute --samples 20 --interval-ms 200 --timeout-s 15 \
  --output "$BESS_RESUME_RUN/usb-diagnostics.json"
```

需要查看即时 P/Q 和有效位时，另开一个有限、串行的只读观察段：

```bash
.venv/bin/python tools/observe_bess_usb.py \
  --execute --samples 20 --interval-ms 200 --timeout-s 15 \
  --output "$BESS_RESUME_RUN/usb-output.json"
```

### 通过条件和模式切换

| 阶段 | 通过条件 |
| --- | --- |
| 只读 | `read_generation=1`，TX 为 12 字节、RX 为 65 字节，控制提交和 P/Q outcome 均为 0；主动结束后的 STOPPED 和错误枚举 STOPPED 属预期 |
| 单轮 | 至少一个有效读代，原控制提交 1 次，`completed_cycles=1`，P 和 Q outcome 均为 ACKNOWLEDGED；完整一轮引擎总 TX/RX 预期为 54/89 字节 |
| 持续 | USB 观察到读代和完成周期在多个采样点增长，提交和 P/Q 确认对应推进，且无 FAULT、UNKNOWN、PARTIAL 锁定；记录原测量反馈 |

只读通过后，切换单轮参数并使用新的证据子目录，重复上面的独立部署和核对步骤：

```bash
BESS_MANIFEST="$BESS_SAVED_RUN/ready-single-cycle-candidate/application-candidate.json"
BESS_MODE_ARGS=(--target-dispatch-return 1)
```

单轮通过后切换持续版，同样新建证据目录再执行，不能覆盖单轮结果：

```bash
BESS_MANIFEST="$BESS_SAVED_RUN/ready-continuous-candidate/application-candidate.json"
BESS_MODE_ARGS=(--continuous --target-dispatch-return 1)
```

单轮结束后的 D200 即时输出可能失效并归零，这不等于向仿真机另发了零指令。用累计周期和 P/Q outcome 判断传输；实际仿真机响应需另看测量和执行反馈。当前接口没有源时间戳，ACK 只表示协议接受，不证明电压稳定。

## USB 诊断与失败处理

D220 至 D251 是 32 个 WORD。USB 原始字节先按小端 uint16 解包；DWORD 再按高 WORD 在前组合。发布首尾序号必须相等且为正，schema 必须为 1。观察器已实现这些检查，不要另写一套地址猜测。

| 地址 | 含义 |
| --- | --- |
| D220 至 D221，D250 至 D251 | 发布首尾序号 |
| D222 | 诊断版本 1 |
| D223 至 D225 | 引擎状态、引擎错误、rawTCP 错误 |
| D226 至 D229 | 读代、完整 P/Q 周期数 |
| D230 至 D233 | 累计 TX、RX 字节 |
| D234、D235 | P、Q outcome：0 未发送、1 在途、2 已确认、3 明确拒绝、4 未知 |
| D236 至 D239 | 当前 FB 错误、操作、阶段、最后 dispatch 返回值低 16 位 |
| D240 至 D245 | 名义毫秒、控制错误、业务使能、控制提交次数 |
| D246 至 D249 | 调用次数、报告连接状态、物理时钟未绑定标志 0 |

细查调用参数使用固定只读 profile `bess-client-io`；D1028 为 CONNECT ErrorID，D1054 为 CLOSE ErrorID。最后 dispatch 和错误字段可能已被 CLOSE 清理覆盖，不能把它当成先前 SEND 的返回值。

- 连接拒绝时停在网络或服务排查，不改算法、不反复烧录相同应用。502 曾读通过，恢复时仍需重新验证。
- 任一业务写发起后结果不明，或只完成 P 确认，保留 UNKNOWN 或 PARTIAL。不得自动重发、重连重放、发零，或用 STOP/RUN、重载程序清除未知状态。先在授权范围做只读核对，再明确记录后续新操作。
- 下装结果未知也不能直接 RUN 或重试下装。保存原始请求结果，独立核对实际文件；失败事实不能覆盖成成功。
- 避免整读 `cur-error-list` 的 528 字节返回：本轮曾遇 512 字节包、ZLP 和尾包残留；优先 `cur-error-first`。旧错误及 IN-only 清理记录已保留，不能无依据再次发清理命令。
- 当前 5 ms 是扫描推算名义时间，物理周期、最坏延迟和测量年龄尚未实测。重启或断电后的未决写保持未认证，不能当成已完成恢复机制。

## 证据保存和接班验收

新操作保存原始 JSON、所选 manifest 哈希、构建哈希、设备发现位置、17 文件核对结果以及 USB 观察。保持历史 `client-full-*`、`client-read-only-probe-*`、`read-stage-*` 原样，不把 `ready-*` 的预检记录冒充真机结果。全部关联路径和核心文件哈希已列入[交接 JSON](PLC_NET2_HANDOFF_2026-12-02.json)。

本轮代码验证分别包括 MAIN 主机和 UBSan 场景、部署器严格参数检查、USB 解码与超时检查；原有结果见当前状态。此次交接再次通过三份本地预检，没有重新执行设备测试。文件、模型、构建和旧故障已经有明确入口，后续工作从服务与 rawTCP 真机收发验收继续，不再重复开发这些模块。
