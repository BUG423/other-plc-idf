# 用同一帧数据看梯形图、ST 与时序

`plcidf watch` 在本机浏览器里显示一个项目的变量和逻辑。页面没有强制变量、写寄存器、启停 CPU 或下装的入口。关掉页面、暂停播放或冻结画面都不会改变控制程序。

## 先看电机为什么还没启动

在装好 SDK 与 MatIEC 的仓库中运行以下命令，打开终端打印的本机地址。

```bash
plcidf -C examples/open_linux/motor watch --verify
```

1. 选择 `start_delay_boundary`，点击变量表的 `MOTOR`。第 1 帧有启动沿，`REQUESTED` 已经为 1，`STARTUP_DELAY.Q` 仍为 0。选中线圈后，页面列出各并联支路中未满足的触点，点击触点名可继续定位。
2. 在底栏逐帧前进。第 3 帧已经过 40 ms，定时器仍未到时。第 4 帧经过 60 ms，`Q` 变为 1，`MOTOR` 变为 1，`STARTING` 变为 0。第 6 帧收到停止输入，电机和定时器复位。
3. 点击网络左侧的 `L25` 可回到定时器调用行。切换到“时序图”，点击曲线即可回到对应采样帧。时序图横轴按帧等距，各行纵轴独立缩放，断点表示数据缺失。底栏给出该帧的实际时间或 IEC 虚拟时间。
4. 点击右上角“只读”查看会话、源码、程序、构建、可执行文件以及回放报告的身份。未提供的字段显示“未知”。用 `Ctrl+C` 关闭服务。

![电机示例的梯形图、扫描值和未满足条件](../assets/motor-watch.png)

### 核对采样范围

左栏的 **有值 14/14** 表示当前帧的 14 个观测点都有值，`FALSE` 和 `0` 都计入。点 **I/O** 可切换到项目声明的输入、输出，分母随之切换。只有输入输出时省略此按钮。搜索和“只看变化”不会缩小分母。**未知** 可列出没有有效采样的接口。只声明而没有绑定采样的变量会保留在全部变量列表中。

先核对顶部的目标、运行或回放标记和源码版本，再判断图中通路。接口值来自同一帧，通路按扫描末值推断。要知道某条语句是否真正执行过，需查看[执行轨迹](TRACE.md)。部署后自动打开只读监视可用 `plcidf deploy --execute --watch`，其中部署阶段会下装并启动应用，详见[部署契约](ADAPTER_WORKFLOW.md)。

### 看清操作前后哪些接口发生了变化

在第 3 帧点击 **设为基准**，前进到第 4 帧，点 **只看变化**。可以看到 `STARTUP_DELAY.ET` 从 40 ms 增至 60 ms，`MOTOR` 从 0 变为 1。可继续按变量名或类型搜索。点基准帧号可改用当前帧，点旁边的 × 可清除。基准仅保存在当前页面，切换场景、重新验证草稿或切换运行会话后自动清除。

比较以两帧都已知的扫描末值为准。悬停在“只看变化”上可查看参与比较的接口数量。当前帧过期或断线时，跟随模式恢复显示未知接口，变化数量用横线表示。手动冻结的历史帧仍可回看。选“未知”可单独查看缺失值。采样间发生又恢复的变化可能看不到，逐次写入要结合执行轨迹核对。

### 实时观测和历史回放

| 使用场景 | 命令与副作用 |
| --- | --- |
| 已启动的本地程序 | `watch --run-id "$RUN_ID"` 只读现有运行记录和监控结果 |
| 本地场景验收与展示 | `watch --verify` 编译、部署到本地运行时、执行场景，更新项目的 `.plcidf/verification.json` |
| 查阅已有报告 | `watch --replay` 读取报告和原始采样，默认使用上述路径。`--report` 可指定项目相对路径或绝对路径 |
| 导出离线页面 | 给 `--verify` 或 `--replay` 加 `--output /path/to/view.html`，仅新建文件，父目录须已存在 |
| 项目适配器 | schema3 项目用 `watch` 预览只读请求，`watch --execute` 才开始定时调用可信适配器的 `monitor` |

`--verify` 及 `--replay` 的页面都标注“场景回放”。播放速度固定为每帧 500 ms，便于观察短暂状态。每个场景都从独立运行实例开始，不承接上个场景的状态。验收结果按历史报告标记。断言失败的场景仍可回看，导出返回 `ok=false` 和非零退出码。若源码或需求已修改，应用 `--verify` 重新生成报告。

```bash
plcidf -C examples/open_linux/analog_hysteresis watch --verify
# 在已运行过 verify 或 watch --verify 的工程里生成一个可直接打开的 HTML
plcidf -C examples/open_linux/motor watch --replay --output /tmp/motor-watch.html --json
```

HTML 内含 **ST 原文、场景名称、每帧数值和构建身份**，不依赖网络。请仅在获准范围内分享。现场工程的页面和采样不要放入公共 SDK 或公开发布。

### 实时看计数器

以下流程在本地创建临时示例。`flash` 只向本地运行时安装编译结果。若已有 `run_id`，直接使用最后一行即可。

```bash
app="$(mktemp -d)/counter_demo"
plcidf init "$app" --json
plcidf -C "$app" build --execute --manifest "$app/build-pointer.json" --json
release=$(plcidf -C "$app" flash --execute --manifest "$app/build-pointer.json" --json |
  python -c 'import json,sys; print(json.load(sys.stdin)["manifest_path"])')
RUN_ID=$(plcidf -C "$app" run --manifest "$release" --duration 120 --sample-ms 50 --json |
  python -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
plcidf -C "$app" watch --run-id "$RUN_ID" --sample-ms 100
```

浏览器保留最近 300 个收到的采样帧。可冻结后逐帧查看，再按播放键返回最新值。已停止或已完成的程序显示最后一帧并明确标为历史。连接中断、样本过期、构建变化或身份校验失败时，撤掉未经确认的当前值。恢复后不会把断线两端的点连成连续曲线。

实时页按运行实例的采样间隔判断有效期，适配器使用监视频率。浏览器将请求耗时计入样本年龄，达到 500 ms 和三倍采样间隔中的较大者时撤下当前读数，重新收到有效帧后恢复。拖动期间画面临时冻结，采样仍在继续。若跟随采样时断线或数据过期，界面会取消拖动并显示未知。手动冻结的历史帧仍可回看。

`run --sample-ms` 决定本地运行时输出样本的间隔。`watch --sample-ms` 是读取最新样本与页面刷新的间隔，默认 250 ms，可设 100 至 10000 ms。**刷新可能漏掉短脉冲**。需要查看每一扫描的逻辑边界时，用逐扫描场景回放。图形刷新不承担控制调度，也不能用来验收硬实时性能。

## 怎么读图

| 显示 | 证据与限制 |
| --- | --- |
| 变量表、行内数值、线圈下方数值 | 来自同一帧的扫描末值。布尔量用 1/0，`TIME` 用毫秒，其他数值按原始类型显示 |
| 绿色、灰色、橙色虚线 | 分别表示按末值推导的导通、断开、未知。常闭触点取反，触点下方仍显示变量本身的值 |
| 线圈颜色与“末值” | 符号和出线按这个网络的通路着色。若后面的网络再次写同一变量，线圈下方的“末值”可能不同。开启轨迹后可从“写入”或连续数值查看实际写入情况 |
| S / R | 置位或复位的条件与最终变量值分别显示。条件不成立时，变量可能仍保持先前值 |
| `EN` | 条件赋值的使能条件，未使能时不执行该赋值 |
| 写入前未知 | 同一扫描后面还可能写入此变量。不能用末值倒推触点读取时刻的值 |
| 功能块 | 左侧为输入，右侧为输出。定时器可见 `IN/PT/Q/ET`，计数器可见 `PV/CV` 等。没有读到的引脚保持未知 |

点变量表上方的“未知”可只看没有有效值的点。能从源码识别、运行时未提供采样的成员归入“声明可见 · 未采样”。采样版本与编辑草稿不同，草稿不会沿用旧版数值。动态下标的展示方法见[图形表达式](WATCH_EXPRESSIONS.md)。

通路是辅助阅读的推导，不能作为逐句执行轨迹，也不能证明物理端子已动作。支持串并联、常开常闭、异或、条件分支、比较、运算赋值和已识别的标准块。无法可靠推导的路径显示未知。嵌套控制结构和同一扫描的多次写入可在[双向编辑页](EDIT.md#观察一次扫描内的三次累加)结合 `--trace` 查看。离线交换文件的支持范围另见 [ST 转梯形图](ST_TO_LADDER.md)。

### 本地采样范围

- `signals.inputs/outputs` 最多共 64 个直接标量，支持 `BOOL/INT/DINT/UINT/UDINT/REAL`。本地 `sample.values` 的原有契约不变。
- 新构建在扫描后读取 `MAIN` 额外的直接标量、`TIME` 以及标准块公开引脚，见 [采样定义](../../src/plc_idf/backends/watch.py)。包括 `R_TRIG/F_TRIG`、`TON/TOF/TP`、`CTU/CTD/CTUD`、`SR/RS`、`PID` 等。新增的 `sample.watch` 与 `sample.watch_types` 独立于可写输入和场景断言。
- 可展开静态数组、结构体和嵌套用户功能块的可读标量。标准块的私有状态、隐式 EN/ENO 和未支持类型不展开。[执行轨迹](TRACE.md)列出支持的类型、容量与语句覆盖。为限制样本大小，空间不足时整块省略，并报告 `watch_omitted`。旧版 schema 2 采样只能显示当时已采集的值，需重新构建才能增加观测点。
- 源码上限 1 MiB，超过 128 KiB 时仅显示 ST 原文和变量表。单次回放原始采样总量上限 64 MiB。重新读取证据会核对源文件摘要、接口类型、构建与运行身份、文件长度、摘要、扫描顺序和时间。若当时使用了自定义 `--state-dir`，回放也要指定该目录。

## 接入独立设备工程

应用使用 [schema3 目标适配器](../architecture.md#目标适配器契约)。在 `plcidf.json` 的 `target.operations` 中声明 `monitor`，并在顶层提供 `signals`，例如以下片段。

```json
{
  "signals": {
    "inputs": {"ENABLE": "BOOL", "LEVEL": "REAL"},
    "outputs": {"ALARM": "BOOL"}
  }
}
```

适配器须自行设置通信超时、遵守 `request["read_only"]`、读取一致的设备样本，并返回如下结构。这里的内容只示范字段，不能作为实际设备数据使用。

```json
{
  "ok": true,
  "read_only": true,
  "device_access": true,
  "sample": {
    "run_id": "controller-session-3",
    "source_sha256": "<设备运行版本所对应的 ST 摘要>",
    "scan_count": 471,
    "elapsed_ms": 9400,
    "age_ms": 32,
    "values": {"ENABLE": true, "LEVEL": 72.5, "ALARM": null}
  }
}
```

`source_sha256` 是 UTF-8 源码去 BOM、换行规范为 LF 后的 SHA-256。由适配器依据已知运行版本提供，不能拿本地文件冒充设备读回。`run_id` 标识本次会话，`scan_count` 为非负扫描序号，`elapsed_ms` 为会话经过的毫秒数，`age_ms` 为该数据的年龄，均为非负整数。点名大小写与清单一致，缺失或 `null` 表示未知。布尔量必须为 JSON 布尔值。

```bash
plcidf -C /path/to/application watch --options /path/to/monitor.json --json
plcidf -C /path/to/application watch --options /path/to/monitor.json --execute --timeout 3 --sample-ms 500
```

服务只监听 `127.0.0.1`，默认使用空闲端口与随机会话路径。`--port` 可指定本机端口，`--json` 在启动时给出 `url`。多个浏览器窗口共享一个采样进程调度，每次只发起一次 `monitor` 调用，网页请求只读缓存。关闭浏览器并不会结束轮询，须在终端按 `Ctrl+C` 结束服务。调用超时默认 5 秒，最大 30 秒。

相同扫描号长时间重复或样本年龄超过 `max(500 ms, 3 × 刷新间隔)` 时显示过期，收到新鲜数据后恢复。适配器报错、超时、会话改变或无效样本会终止本轮采样，不自动重试操作。重新开启监视需重新绑定会话。SDK 不替设备执行控制或恢复，也不把只读观测当作写入确认。适配器代码由项目提供，须在接入前确认可信和只读。

## 只有接口读数、没有源码绑定的设备

```bash
plcidf -C /path/to/application watch --interfaces --json
plcidf -C /path/to/application watch --interfaces --execute --sample-ms 500 --timeout 12
```

此模式仅适用于 schema3 项目。第一个命令预览请求，不导入适配器。执行时 SDK 在选项里传入 `watch_interfaces: true` 和本次本机观察会话的 `watch_session`。适配器仅执行 monitor，返回顶层 `ok: true`、`read_only: true`、`interfaces_only: true`、`signals` 和 `sample`。信号结构与上文相同。样本中的 `run_id` 须回传观察会话号，`source_sha256` 须显式为 `null`，其他时间、扫描号和值继续按原有契约校验。

页面只显示接口和时序图，明确提示设备身份、运行源码和跨点原子性未经验证，不向浏览器提供本地 ST。首帧确定接口契约，后续点表变化、扫描倒退或会话不符时停止采样。各厂商寄存器、换算、超时与质量判据保留在私有工程。主机的观察会话号不能证明设备未曾重启。
