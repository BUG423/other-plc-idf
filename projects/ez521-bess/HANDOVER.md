# PLC 现场工程交接与恢复运行

## 2026-12-30 本机主线覆盖下装（北京时间）

用户指定用本机 joint-pq 主线覆盖现场版。覆盖前的独立读回备份位于 `target/recovery/live-application-1ad19d642d2f/`，与交付版有两个对象不同。此次未使用离线权重实验。按下方 12 月 7 日的 Mac 复现方式，核对了 31 项构建输入，使用与本机候选逐字节一致的 stuserprog.o 和历史实机验证的配套 stprog.o。可读交付文件及校验值在 `target/recovery/live-application-d4b_xxud/`，Empty 标记来自 `build/macos-rebuilt.UqZAFwsC/candidate/`。旧版 Linux 下装命令不适用于当前只读 target/adapter.py。

Type-C 操作结果为下装前 17 文件与备份一致、STOP 确认、18 文件下载确认、17 文件独立读回一致、RUN 确认。无网线时扫描推进，OPEN_POLL 和 READ_BACKOFF 反复切换，无仿真测量或确认写回。连续模式不限制周期数，读连接无限重试。故障锁、未知写入、部分写入持续 200 次标称扫描后由 PLC 重建会话，使用新读数并完成零指令确认后继续优化，未配置整机故障重启。仿真机晚启动和写确认丢失恢复通过本机模拟测试，实机联机仍待复验。

同日 13:18 用户确认断电再上电，Type-C 保持连接，未接网线。全程只读，未发 RUN。CPU 首尾均为 RUN，扫描发布号从上次 11651 回到 1076，30 秒内 195 次采样持续递增至 7063，观察到 19 次从退避重新进入连接尝试。17 个可读文件与交付版逐字节一致。确认本次冷启动与断网持续重试，未验收拔除 Type-C 后的冷启动、接入仿真机后的真实闭环或整机故障重启。

## Mac Type‑C 恢复记录（2026-12-07，北京时间）

- 从当前 PLC 只读取回 17 个应用文件，私有备份及校验值在 `target/recovery/live-application-d4b_xxud/`。恢复的厂商工程输入来自本地提交 `5d99759`，保存在 `target/recovery/5d99759/`。
- `tools/recover_macos_build_inputs.py` 用现场读回和历史厂商对象重建构建输入。移除并重新生成四个 TCP 绑定后，生成的符号表与现场原始字节相同。恢复输入在 `target/recovery/reconstructed-inputs/`。
- 使用 Mac 上的 Ubuntu ARM64、MatIEC 和 LLVM 20，重新构建 joint‑pq 并通过完整 18 文件候选校验。离线候选在 `build/macos-rebuilt.UqZAFwsC/candidate/`。新 `stuserprog.o` 与实机运行版逐字节一致，新 `stprog.o` 有 66 个额外导入，留作离线候选。原交付回执保留历史含义。
- `tools/easy521_macos_usb.py` 通过 Mac 原生 Type‑C 串口复验读取、STOP、下装、独立读回和 RUN。实际写入的是已逐字节核对的运行镜像，沿用现场读回的 `stprog.o`。18 个文件发送获得确认，17 个可读回文件全部相等，独立状态读回 RUN，扫描发布号 17→118。证据见 `build/macos-rebuilt.UqZAFwsC/type-c-restored-application-validation.json`。
- Mac 验证时未启动仿真，PLC 继续等待 NET2。P/Q 闭环及新链接对象的设备验收仍待单独完成。

更新日期：2026 年 12 月 4 日，北京时间。接手者先阅读本文件，再操作设备。今天已停止电脑端 USB 监控，没有发送 PLC STOP/RUN，也没有改动控制参数。

## 1 当前状态与第一步

当前实际烧录的是 **joint-pq 联合 P/Q 优化策略，joint native MAIN v2**。当天最后只读检查为 USB GCM 原始值 1（现有 RUN 映射），MAIN 扫描发布号持续增长；通信处于 READ_BACKOFF，error=3、raw_error=3，新会话 generation=0、cycles=0。用户已明确说明模型停止。因此收尾时没有有效新测量，不能把等待状态当成算法效果或恢复成功。

下次先重新启动仿真模型和 Modbus TCP 服务，保持 NET2 连接，观察 PLC 能否自主恢复读算写。日常恢复先观察已烧录应用，不必先重新编译或刷机。完全断电后是否自动进入正常闭环，仍未独立验收。

只有一份当前设备数据文件：

```text
/home/zss/workspace/repo_governance_work/other-plc-idf/projects/ez521-bess/data/plc_70ca4d96c9f4.csv
```

停止监控时共 10305 条数据。最后一个采样时间为 2026-12-04T14:20:56.604581+08:00。电脑监控停止期间不补造数据。

## 2 最快恢复步骤

### 2.1 连接和模型

- PLC NET2 → 真实仿真机；NET1 不使用。
- PLC Type-C/USB → 电脑，用于下装和只读监控。
- 仿真机运行模型并提供 `192.168.5.13:502` 的 Modbus TCP 服务。
- PLC 为客户端，主动读、按策略计算、主动写回。电脑不是 Modbus 转发器或控制器。

### 2.2 进入现有环境

以下命令都在 WSL 执行，使用现有工具链，不安装 MATLAB，不调用 Windows 厂商编译软件。

```bash
cd /home/zss/workspace/repo_governance_work/other-plc-idf/projects/ez521-bess
export PLC_IDF_PATH=/home/zss/workspace/repo_governance_work/other-plc-idf
export PLCIDF_ROOT="$PWD"
export PYTHONPATH="$PLC_IDF_PATH/src:$PWD/python:$PWD"
python3 -m plc_idf.cli -C "$PWD" check --json
```

`check` 只验证工程契约，不访问 PLC，也不表示已经编译或部署。

### 2.3 自动准备 USB，并只读一次 CPU 状态

```bash
python3 tools/read_easy521_usb_runtime.py \
  --transport linux-native --profile gcm-state \
  --linux-device auto --timeout-ms 1000 --execute
```

该入口负责当前连接的自动发现及已有 WSL/USB 主机准备，再执行一次固定读取。它不发 PLC RUN/STOP。USB 重插后必须重新发现，不能照抄旧 BUSID 或 Linux 地址。当天设备为 `0471:a531`、Linux `001:008`；这些是当时连接信息，不是永久设备身份。

已有自动共享配置；遇到需要系统权限的主机准备时可能出现系统确认窗口，不需要用户手工重复输入 PowerShell 的 usbipd 命令。若主机准备返回失败或 unknown，先核对返回事实，不重复设备写命令。

### 2.4 开始监控

```bash
python3 -m plc_idf.cli -C "$PWD" monitor \
  --execute --options config/monitor.json --timeout 330
```

默认每秒追加一次，持续 300 秒；可在同一选项文件调整时长和间隔。SDK 适配器单次超时上限为 600 秒，外层超时必须大于监控持续时间。长期直接监控可用现有脚本：

```bash
PLCIDF_USB_LOCATION="$(python3 -c 'from ez521_adapter.usb_linux import discover_easy521; x=discover_easy521(); assert x["status"]=="ready", x["status"]; print(x["selected"]["linux_device"])')"
python3 tools/monitor_device.py --execute \
  --linux-device "$PLCIDF_USB_LOCATION" \
  --duration-s 3600 --interval-s 0.1 --show-status
```

此脚本只读 USB，追加同一 CSV；诊断仅显示在终端。100 ms 是观测间隔，实际控制更新约 200 ms。同一控制代次未产生新测量时 CSV 输入列留空。禁止同时运行多个 USB 监控、下载或 CPU 操作进程。做其他 USB 操作前先用 Ctrl-C 停止当前前台监控。

### 2.5 判断已经恢复

至少连续观察到：新测量代次增长、完整周期数增长、P/Q 对应确认状态出现 ACKNOWLEDGED=2，且通信错误归零。只看到 RUN 或旧的 P/Q 数值，不能声称恢复。模型停止但服务器仍返回旧数据时，没有模型源时间戳也不能证明模型还在计算。

若模型和服务已确认运行而 PLC 仍长期等待，先记录当前诊断并核对输入，不先修改策略。需要人工重新启动应用时，先停 USB 监控，再显式执行：

```bash
python3 -m plc_idf.cli -C "$PWD" stop --execute --options config/usb.json --timeout 60
python3 -m plc_idf.cli -C "$PWD" run  --execute --options config/usb.json --timeout 60
```

两次操作分别核对完成结果；unknown 不自动重放。人工启动必须标明人工介入，不能记成自主恢复通过。当前新应用每次新会话先取得一组 P=0/Q=0 的真实写入确认，再进入优化。

## 3 设备接口与数据含义

| 项目 | 当前约定 |
| --- | --- |
| PLC | 汇川 Easy521/EZ521，当天记录的 MAC 为 70ca4d96c9f4 |
| PLC 记录地址 | 192.168.5.88/24；不是仿真机地址 |
| 仿真机 | 192.168.5.13:502，Unit 1 |
| 读取 | FC03，零基地址 0–27，共 28 个 16 位寄存器 |
| 四项真实外部量 | 0–3 电压，4–7 线路有功，8–11 线路无功，12–15 负载 |
| 有功命令 | FC16，28–31，共 4 个寄存器 |
| 无功命令 | FC16，32–35，共 4 个寄存器 |
| 网络数值编码 | IEEE 754 binary64，字节和寄存器均大端，沿用原 Python 合同 |
| 后三槽 | 16–27 仍在读取范围内，不称为三项额外测量；当前控制使用内部估计的 SOC/Pess/Qess |
| 代码数值 | 控制器内部 REAL32，以模型 p.u. 口径解释；换为实际 MW/Mvar 前核对基值 |
| USB 状态 | D220..251 诊断 schema1；D1060..1099 联合策略上下文 schema1 |

CSV 固定七列：`timestamp_beijing,voltage,loading,active_power,reactive_power,p_cmd,q_cmd`。注意 CSV 的负载列在有功/无功之前，与线上四个量的顺序不同。

联合策略 CSV 的 P/Q 来自该计算使用的上一确认历史，可能滞后一个控制代次；它不是未经确认的计算候选，也不是实际储能功率测量。SOC/Pess/Qess 是内部 chart58 估计，不能称为真实 BMS/PCS 反馈。初始尚无确认、数据过期或新会话未形成有效快照时留空，不用零填充。

NET2 地址当前仍由 `tools/bess_native_raw_tcp_hal.c` 与 `tools/bess_native_modbus_client.c` 中的固定绑定决定。`config/runtime.toml` 记录合同和默认策略；只改其中的 IP 不会改变已烧录的地址。

## 4 当前源码和实际烧录版本

| 作用 | 当前入口 |
| --- | --- |
| 工程清单 | `plcidf.json`，schema3 |
| 策略选择 | `config/runtime.toml` 的 `[control] strategy="joint-pq"` |
| 联合算法 | `application/variants/open_linux/bess_joint_pq/main.st` |
| 已有 SOC 方向检查 | 同目录 `safety.st` |
| PLC MAIN 与接入 | `tools/bess_native_joint_client_main.c`、`bess_native_joint_control_adapter.c` |
| 协议和 TCP HAL | `tools/bess_native_modbus_client.c`、`bess_native_raw_tcp_hal.c` |
| Python 独立参考 | `python/ez521_bess/joint_control.py`、`joint_safety.py` |
| 旧策略参照 | `application/main.st`、`reference/modbus_realtime.py` |
| 原始模型 | `models/ieee33_bess_adaptiveys_R2022b.slx` 及同目录另一版本 |
| SDK 路由 | `target/adapter.py` |
| 监控 | `tools/monitor_device.py`；决策快照核对为 `tools/bess_joint_context.py` |

最后实际下装的是 `build/20261204T055354Z-joint/`，已完成完整应用下载、17 文件独立读回相等和 RUN 读回；不是只生成一个 ARM 对象，也未替换系统固件。

```text
实际下装凭据：build/latest-joint.json
build_sha256：67716d6ce2d5a5f51329957718e5365a545b12abc40447b0071e6a49157a87f3
source_sha256：150ab0b480d3f4e28d8e3a6cb23d789118a2a3b2cd684c20d4a8818c32a7f140
source_tree_sha256：218f912c5b8983df5f174d14218ef832f8dbbc89cb36d3ef982a478ac67f9df7
manifest_sha256：df08ae7e3f975e088b56e28085627418c39d91126bb744840e57250e23ebe3e3
```

`build/latest.json` 当前是后来生成的 `20261204T055758Z-joint-53db76` 离线候选，构建哈希 `44555cdb2d3a60c881c524cbfe554acd2950331bb9dc535c990cff953b818278`，没有下装。不得把 latest 文件名当成部署事实。收尾时实际已下装候选的本地完整性再次通过验证，包含 18 文件。

## 5 如何重新烧录或修改

### 原样重新下装今天实际运行的版本

先停 USB 监控，再执行；不要先 build 覆盖选择：

```bash
python3 -m plc_idf.cli -C "$PWD" flash \
  --execute --options config/flash-current.json --timeout 180
```

该选项固定使用 `build/latest-joint.json`，执行 STOP → 完整下载 → 17 文件独立读回 → RUN。flash 默认不启动；本选项显式设 `run_after=true`。核对 `files_verified_count=17` 和 RUN 读回后，再启动监控验收新代次。

### 有新修改时

只修改当前策略/接入链，按小步构建、下装、真机观察，五分钟内优先交付可运行增量，不引入无关控制流程。

```bash
python3 -m plc_idf.cli -C "$PWD" build --execute --timeout 60
python3 -m plc_idf.cli -C "$PWD" flash \
  --execute --options config/flash-built.json --timeout 180
```

第二条明确选择本次 `build/latest.json`。每步核对成功后再进入下一步，不能把编译成功当成烧录成功。已知原始基线在 `target/baseline/`，符号绑定在 `target/bindings/`，厂商输入在 `target/easy521/autoshop/BESS_E521_DEV/`；保留这些复现输入。

`bench_initial_zero_provisioned` 是旧参数名；当前来源范围为 `plc-zero-command-ACK-before-optimizer`，由 PLC 自己在新会话完成零指令确认，不需要电脑先给仿真机写零。旧头文件中的服务器预置文字尚待统一，不能照其旧注释重新增加主机清零流程。

## 6 今天已完成的验收

| 对象 | 实际结论 |
| --- | --- |
| 公共 SDK | Linux ST 编译、部署、本地运行、监控及发行包安装完成；325 项测试和两组 GitHub CI 通过 |
| 目录 | SDK 公共；现场工程集中在本仓库 `projects/ez521-bess/`，整体 Git ignore；不提交现场文件 |
| 旧策略 native v5 | 真实 NET2 读算写；拔线接回、停模重启均观察到自主恢复，电脑未替 PLC 发启动命令 |
| 新策略 joint native v2 | 已真实下装、读回、运行；P/Q 均出现非零调节；相关 283 项回归通过 |
| 数值核对 | 15 组真实决策快照与 Python 参考均匹配，最大 P/Q 绝对差约 6.8e-6 pu |
| 通信周期 | 同段完整读算写平均约 203 ms；USB 主机单调时钟观测，不是 5 ms 最坏执行时间证明 |
| 交付计时 | 13:51:24 → 13:55:32，首次真机闭环验收 4 分 08 秒；持续 CSV 于 13:56:12 恢复，4 分 48 秒 |
| 梯形图 | 公共 SDK 已支持 BOOL ST 子集导出 SVG/PLCopen XML；复杂 P/Q 算法未完整转成可烧录 LD |

新策略的阶段性观测表明平均电压、负载已在目标附近，但固定阶跃叠加高斯扰动时负载上限裕量不足；不能宣布比旧策略更优，也不能由指令确认宣称真实储能功率已跟随。详细指标和当天过程保存在 [当天记录](docs/history/SESSION_2026-12-04.md)。

## 7 尚未完成与下一次优先事项

1. **先恢复模型，再观察新策略自主恢复。** 今天最后一次“已添加”后出现 VALUE 输入拒绝，后续进入连接等待；用户确认模型已停止。因此这一轮随机扰动响应时间和调控效果没有验收，新策略的恢复能力也不能借用旧 v5 的真机结论。
2. **定位实际被拒绝的输入。** engine 当前仍检查 7 个读取槽，接受范围为 V 0.5–1.5，Pline/Qline ±2.5，loading 0–2，SOC 0–1，Pess/Qess ±1。四输入配置下后三槽实际不用，仍可能影响接入校验。今天未核实被拒绝的是哪一槽，不猜测、不把调试范围写成硬件额定值。先获取完整、对应本次响应的 FC03 数据再决定最小修正。
3. **按过程测调控。** 模型持续运行，在可对齐的时刻施加扰动；分别记录首次有效新测量、计算变化、写入确认、首次回到 V=0.95–1.05/L≤0.95、随后 10 秒达标率及再越界。USB 可用 100 ms 观测，物理控制仍约 200 ms。源码时间戳缺失时，不冒充已知模型施扰的精确时刻。
4. **重复验收 joint v2 的停模/断线、写入中断和完全断电冷启动。** 今天前两项真机通过属于旧策略 v5；新应用最后仍处于等待，不能合并为全面通过。
5. **再评估参数与模型。** 噪声随扰动进入电路，需区分真实越界、噪声响应和自激振荡；固定灵敏度、缺少边界裕量与内部反馈估计均限制结论。先对照同一扰动和噪声序列，不擅自增加滤波、优化权重或保护锁。

错误命名不要混淆：引擎 error=9 是 VALUE，error=3 是 HAL；厂商 FB 的 ErrorID9 是另一个字段。输入拒绝、TCP 连接失败、CPU STOP 和应用卡死分别取证。

CSV 主机时间出现过回退。保留原始北京时间，不篡改排序或填补空段；响应时差用单调时钟或经过验证的模型源时间戳。100 ms 采样下的同代空行不是丢包证明。

WSL USB 若卡在 `usb_kill_urb`/D 状态，应检查当前目标的 CDC 接口占用；今天曾通过核对 `0471:a531` 后只解除对应控制接口绑定解决。旧 sysfs 名称 `1-1:2.0` 不得硬套到重新连接的设备；不要反复 attach、重装 SDK 或用厂商 GUI替代已经存在的 Linux 下装路径。

## 8 验证命令与协作边界

只做说明检查不触碰设备：

```bash
python3 -m plc_idf.cli -C "$PWD" check --json
python3 -m plc_idf.cli -C "$PWD" flash --options config/flash-current.json --json
```

相关回归使用已有 SDK venv：

```bash
"$PLC_IDF_PATH/.venv/bin/python" -m pytest \
  tests/tools/test_bess_native_joint_client.py \
  tests/tools/test_bess_native_joint_client_deploy.py \
  tests/tools/test_bess_joint_control.py tests/tools/test_bess_joint_control_st.py \
  tests/tools/test_bess_joint_safety.py tests/tools/test_bess_joint_safety_st.py \
  tests/tools/test_bess_joint_context.py \
  tests/test_monitor_status.py tests/test_project_adapter.py -q
```

公共 SDK 当前提交为 `0628cf86bb98ee155cdec24f6edc2b81402e9226`，仅 `main` 分支。现场工程、模型、厂商对象、运行 CSV 和本交接不提交公共 GitHub；公共旧历史曾包含现场资料，本轮没有改写历史。不要删 `build/20261204T055354Z-joint/` 或复现必需输入，不新增并行设备日志。

控制主链只有：**读取 → 指定策略处理 → 写回**。USB 是旁路；未知写入不伪造 ACK，新会话不重放旧缓冲。停止电脑监控不会发 PLC STOP。今天收尾没有替换系统固件、没有安装 MATLAB，也没有对最后的等待状态发人工重启。
