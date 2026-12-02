# BESS PLC 重构现场与验证记录（2026-12-01）

需求和分工见[验收基线](../requirements/BESS_PLC_REFACTOR_2026-12-01.md)、[任务表](BESS_PLC_TASKS_2026-12-01.md)。本记录逐项区分原始观测、静态解释和未验收能力。历史报告保持不变。

本轮已完成控制器/邮箱 ST 重构、真实 ST 本地编译执行、TCP localhost 到已编译 ST 的四模式测试，以及资产和数据整理。另生成了不可下载的 ARM 对象。真实 Easy521 完整策略应用和物理以太网尚未验收；USB 固定只读成功后，应用备份尝试失败，失败与主机收尾另列，未执行设备写操作。

## 本次原生 USB 只读会话

本次 USB 共享前置已解决，用户设备由 Windows `1-1` 附加到 WSL，Linux 枚举位置为 `001:002`，VID:PID=`0471:a531`。93 字节 USB 描述符 SHA-256 为 `be0da4a2a37147d2e0068bb492bf0eb89ea067e2808ecdcf6a756b0ddbd51351`，与历史描述符一致。位置、产品标识和相同描述符不构成 CPU 型号、固件、序列号或应用身份认证。

WSL 使用原生 `libusb1` 执行一次固定 `gcm-state` 请求，单次传输超时 2500 ms，取得关联原始响应 `0b0001017f630000050000`，正文值 `raw0`。厂商静态映射将其解释为 STOP，但本次 `device_calibrated=false`、`state_semantics=unknown`，CPU状态与应用执行仍未通过校准验收。

该次会话 `plc_writes=0`，没有 RUN、STOP 写指令、应用下载或固件替换。为读取临时释放主机 `cdc_acm` 接口，结束时驱动及节点所有者/权限恢复成功，`cleanup_errors=[]`。USB 管理员共享不是当前剩余阻塞。

原始私有记录位于 `.plcidf/bess_supervisor/20261201T033712Z/native-session.json`，SHA-256 为 `0c7bce281abadb0b0ea07411f7448a23a06264a56f8b68fc81fb671402bd3710`。本公开摘要只披露相关设备位置、协议和恢复结果，不复制主机网卡等无关信息。此哈希对应该次原始记录，不是 PLC 程序或构建哈希。

## 后续只读应用备份失败与主机收尾

后续会话尝试从同一 USB 通道读取应用文件以准备备份，**第一个文件没有完成读回，没有得到完整备份**。外层设定 45 s 超时，但子进程 `121309` 进入 Linux 内核 `D` 状态，等待位置为 `usb_kill_urb`；发出终止信号后仍需等待内核返回。缺失原始文件事务报告，无法确认读取请求具体完成到哪一步，读取阶段结果保留 `unknown`。这不是应用写入未知：该会话只有上传读取调用，`plc_writes=0`，没有变量写入、CPU RUN/STOP、应用下载或自动重发。

Windows 随后显示目标为 Shared、非 Attached；一次 `usbipd detach` 返回 already not attached。Linux 当时仍保留 vhci port0 的 `1-1`，统筹对这个确定端口写入一次 sysfs detach。命令返回后立即状态未变，不能据返回码声称已经清除。04:21:16 UTC 最终只读检查确认 port0 状态为 free（004）、`local_busid=0-0`，设备 `1-1` 和 USB 节点 `001:002` 已消失，进程 `121307/121309` 均已退出。

备份会话的 finally 留下 `SIGALRM14` 中断及恢复错误：驱动返回 ENODEV，USB 节点返回 ENOENT。它们与设备已移除的现场相符，但不能改写为该会话驱动/权限恢复成功。此前固定 GCM 成功会话的清理成功仍是独立事实。本轮没有重启 WSL、重新附加目标或重新读取/重放；Windows 最后仍为 Shared、非 Attached。主机故障残留已清除，后续可以明确建立新附加会话并重新核对设备身份和 24 V 状态；本轮尚未这样做，USB 文件服务仍未通过验收。

私有原始记录按原貌保留；公开摘要不复制 Windows 其他 USB 设备和持久共享标识：

| 证据路径 | SHA-256 | 支持的事实 |
| --- | --- | --- |
| `.plcidf/bess_supervisor/20261201T041522Z/native-session.json` | `9c6cccb769ef73204ab86624ef6a5a050d6405eab9f0f8d226e8b31f4354325c` | 会话中断、无设备写、finally 两项清理错误 |
| `.plcidf/bess_supervisor/20261201T041522Z/host-detach-recovery.json` | `a73ca08649cfbb4fa951e410530e27d4723e4a3c72ce6af998950cd5eca5b747` | 内核等待、单次 detach 与 Windows Shared 状态 |
| `.plcidf/bess_supervisor/20261201T041522Z/stale-port-detach-result.json` | `18b0773c4c4e6357e0cd45e771031dbbd3facd7a0f2c2e26fec9e8b9569ee652` | 定点 sysfs detach 已发出、立即状态未变 |
| `.plcidf/bess_supervisor/20261201T041522Z/host-final.json` | `c95b840b13b828bed60845a38c12dd8e84dbc2d7d39ed70eae39b0e80d20ac7f` | 04:21:16 UTC 最终端口释放、节点/进程消失，Windows Shared、未 Attached |

2026-10-19 的 RUN 故障、此次 GCM raw0、此次备份失败是不同观察，不相互覆盖；不能由备份失败推断设备应用损坏或没有改变。

## 网络与部署边界

本次只观察到 WSL 虚拟 `eth0` 和 Windows WLAN，没有电脑到 PLC 的物理以太网连接证据。真实网线、PLC 端口、IP、Modbus 服务和变量地址绑定尚未核实。USB 能读不证明以太网已经连通。

本轮新增逻辑邮箱定义了 PC 输入 19 words、PLC 输出 12 words 的候选契约，见[协议说明](../../projects/bess_supervisor/MAILBOX_PROTOCOL.md)。它尚不等于已部署的 D 区映射。此前原生链对受限 MAIN/既有绑定的能力不能外推为完整功能块及全部新变量都已受支持。

## 数据整理与工具预览

完成全仓库基线资产盘点：1394 个跟踪文件、19,129,386 字节，逐项分类并保留路径/大小/Git 内容对象标识。清单对应基线 HEAD，明确不包含用户工作区改动、本轮新文件和忽略的运行数据。原 Python 工作区原始字节 SHA-256 为 `49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c`，保留原内容。

已实际执行以下离线预览，结果均 `status=preview`、连接尝试 0、写入尝试 0：

```bash
python3 tools/bess_modbus.py exercise \
  --endpoint-config projects/bess_supervisor/config/bench.loopback.example.toml \
  --values 1 -1.2 .2 1.1 .6 0 0 --sequence 1 --enable

python3 tools/bess_modbus.py write \
  --endpoint-config projects/bess_supervisor/config/simulator.local.example.toml \
  --pcmd 0 --qcmd 0
```

前一条预览合成测量注入，后一条只是原 binary64 协议指令调试预览；二者不构成 PLC 控制执行或实际网络成绩。

## 实际 ST 编译与本地执行

算法代理已执行真实 MatIEC → C → GCC → Linux ELF，并读取结果逐扫描验收；本记录复核了实际 JSON 报告。该层执行了从 PLC ST 编译生成的代码，运行目标仍为 Linux 本地内存运行时。

| 验证 | 结果 | 证据范围 |
| --- | --- | --- |
| BESS 控制器场景 | 9/9 场景、34/34 断言通过 | 四模式、边界、状态/恢复等场景，真实 ST 本地执行 |
| 邮箱适配器场景 | 7/7 场景、57/57 断言通过 | 首帧复位、重复/半帧、100 ms 超时、配置边界、异常范围、恢复和反向功率 |
| REAL32 长序列差分 | 3128 扫描、90,712 项比较、20 维状态及 9 输出，最大绝对误差 0 | 实际 ST 生成代码与 REAL32 软件基准比较，包含 20 ms 保持测量场景 |

可复现入口：

```bash
python3 plc/easy521/tests/build_open_linux.py --check
python3 plc/easy521/tests/build_mailbox_open_linux.py --check
PYTHONPATH=src python3 -m plc_idf.cli verify \
  examples/open_linux/bess_supervisor \
  --toolchain-dir ~/.cache/plcidf/matiec --json
PYTHONPATH=src python3 -m plc_idf.cli verify \
  examples/open_linux/bess_supervisor/mailbox \
  --toolchain-dir ~/.cache/plcidf/matiec --json
```

私有场景报告归档于 `.plcidf/bess_supervisor/20261201T041703Z/`。控制器成功报告 SHA-256 为 `6b9d740cfc200a8d12c539673d85c03f830e2e997ba5bec832c2473574f1cd53`；长序列摘要 `compiled-differential-summary.json` 的 SHA-256 为 `fffe8a3582b073425cf05282900befbe22830afe4433d1862a4b2f4c2ce8beb4`，同时保留 `/tmp/plcidf-bess-compiled-20261201/summary.json` 原件。初次 SQRT 链接失败报告独立保留为 `initial-link-failure.json`，修正后结果另存，未覆盖失败。

这些结果不证明 ARM 代码已在 Easy521 执行、完整设备应用已打包/下载、5 ms 期限已在真机满足，或以太网已经传输。NaN/Inf 在这组长序列中由主机输入契约拒绝，不算设备通信层拒绝非有限数的硬件成绩。

## TCP 软件回环与实际 ST 联调

协议回归 36 项和 CLI 集成 3 项通过。统筹另外把真实 MatIEC/GCC 编译的邮箱接入 localhost TCP 适配器：一次 FC16 注入 19 words，经两次确定性 5 ms 扫描执行 ST，再经 FC03 读出 12 words。正常、低压、正向过载和反向过载 4 个案例均通过，结果来自已编译 ST，没有用 Python 策略计算代替执行器。

该测试入口为 [test_bess_st_tcp.py](../../src/plc_idf/tests/test_bess_st_tcp.py)。适配器在本机执行确定性扫描，验证报文到 PLC 源码的契约；它不代表 Easy521 ARM、真实 D 区绑定、物理以太网、服务端原子性或实际 5 ms 调度。

```bash
PLCIDF_OPEN_LINUX_TOOLCHAIN="$HOME/.cache/plcidf/matiec" \
  PYTHONPATH=src python3 -m pytest \
  src/plc_idf/tests/test_bess_modbus.py \
  src/plc_idf/tests/test_bess_cli.py \
  src/plc_idf/tests/test_bess_st_runtime.py \
  src/plc_idf/tests/test_bess_st_tcp.py -q
```

最终全套集成回归由统筹执行：1803 passed、13 skipped、1 deselected，另有 1097 subtests passed，耗时 96.74 s，包含真实 ST→TCP 的四个模式用例。13 项跳过涉及可选 LLVM/LLD 环境或未配置原生路径等前置；这些结果属于软件验证，不是硬件验收。

```bash
PLCIDF_OPEN_LINUX_TOOLCHAIN=/home/zss/.cache/plcidf/matiec \
  .venv/bin/python -m pytest \
  src/plc_idf/tests wsl-tools/tests tools/tests \
  -k 'not test_devices_real_readonly' -o addopts='' \
  --junitxml=.plcidf/bess_supervisor/integrated-tests.xml -q
```

该次 JUnit 原件 `.plcidf/bess_supervisor/integrated-tests.xml` 的 SHA-256 为 `071ef93bdf8fa40e192167219f9efecff5ff71ce3d6a8f17f5f12a4c4e34f2d8`；XML 计入子测试后共有 2913 项，failures/errors 均 0。主测试数量、子测试数量与硬件验收等级分开陈述。

最终 BESS 与分发配置定向复核另有 68 passed、0 skipped。报告 `.plcidf/bess_supervisor/bess-final-tests.xml` 的 SHA-256 为 `1fea383a0b077339b5c75837295bda3c6929db83033b69bcc77e599b8cea80d1`。

## 独立分发与最终证据汇总

04:23:44 UTC 分发验收通过：sdist → wheel → 仓库外独立安装，并核对两份新增 BESS ST 工程随包资源和安装后的 BESS 默认零网络预览。此前分发检查先后发现两处固定资源列表未包含 BESS 工程；补齐对应资源集合后重新验收，没有绕过资源一致性检查。

私有分发报告 `.plcidf/bess_supervisor/distribution.json` 的 SHA-256 为 `3d40e08c45e297b83165444f03cb6c5a44a563480fbb4374ccef3c17883b762c`。其中 wheel SHA-256 为 `8db97d541e37f1225f0faf99913e9da8aca9da3d8d1c974cbc44fedfcc354516`，sdist SHA-256 为 `823fcf3076ea25791e16559b2ed0a838637fc97a32e8280d5538b8fb0bbb243a`。安装验证不是 Easy521 应用打包或下装验证。

统筹汇总 `.plcidf/bess_supervisor/final-validation-summary.json`（SHA-256=`abd557bf989082cc52720a99b26ad94e157112fbfe915ded7b65a44e30e672f4`）关联原 Python、通信/ST/CLI 源码、两份测试报告及硬件未验收项。源码、Linux 构建、ARM 对象和设备部署标识分别记录；完整策略部署 ID、CPU 身份均保持 null。

## WSL 原生 ARM 编译与完整应用缺口

实际 MatIEC → C → Clang 已生成 ELF32 ARM 可重定位对象 `controller.o`（5940 B，SHA-256=`280e20da087bf3ab614dc9ca421a7da2bcda3d85cd2854d78a38446a96097318`）。这是完整控制器算法的对象编译证据，`downloadable=false`、`complete_application=false`、`arm_code_executed=false`，尚不能下载为完整 Easy521 应用。

私有报告 `.plcidf/bess_supervisor/20261201T041703Z/arm-object-fixed/report.json` 的 SHA-256 为 `39fcb1c4105a76544a7df1b421664d60de74ac070cfcfb70d242d238e2ee8c30`。初次适配器类型名错误的报告 `arm-object/report.json` 保留，修正版另建目录。没有把厂商原始二进制、完整反汇编或系统镜像新增到仓库。

完整原生应用仍需以下四项证据：

1. 解析并验证目标运行时依赖：当前唯一未定义符号为 `iec_lib_sqrt(double)`。
2. 确认 loader 对静态状态的分配、初始化与生命周期：当前 `.bss` 含 412 B 控制器实例，尚无目标 loader 支持证据。
3. 对接厂商 MAIN ABI、任务/中断分派并验证扫描周期：当前导出 `PLCIDF_BESS_STEP` 只是离线 C 接口。
4. 完成实际 I/O/全局变量/Modbus 映射和应用包装，再以独立下装、状态和策略读回证明目标运行；目前输入/输出没有设备绑定。

这些软件与连接缺口不能通过接上网线或取得 USB 枚举自动消除。本轮原生应用构建、烧录、Easy521 策略执行和真实网口验收均保持未完成。
