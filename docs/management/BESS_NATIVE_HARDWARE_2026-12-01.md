# BESS WSL 原生构建、USB 下装与真实 PLC 网口验收（2026-12-01）

本次已完成 **WSL 编译完整 BESS ST → ARM 链接/绑定 → 18 文件应用下装 → 独立文件读回 → CPU 状态确认 → 真实 PLC 经以太网计算并返回控制结果**。电脑生成合成测量，控制策略在用户连接的 Easy521 上执行；39 个输入帧全部通过，含四模式、SOC 闭锁、无效输入、通信超时和 30 步电脑模型闭环。

本记录接续[首阶段软件/USB记录](BESS_PLC_STATUS_2026-12-01.md)和[第二阶段网络与候选记录](BESS_NATIVE_DEPLOYMENT_STAGE2_2026-12-01.md)。旧失败、首次未识别网卡及未验收记录均原貌保留，本报告补充后续事实。

## 本次程序与目标绑定

| 项目 | 本次值 |
| --- | --- |
| 原 Python | `modbus_realtime.py`，SHA-256=`49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c`，用户原内容保留 |
| 实际编译 ST | `examples/open_linux/bess_supervisor/mailbox/main.st`，SHA-256=`3f611669588a47755092f5eac6fb846d8822f44bd57b57b0d472af0da7356196` |
| 构建报告 ID | `dc8c18e2c4c1c1b8f66377ba4b1fd9d5852830cad57ebdd6b6de66adb6cb0099` |
| 18 文件候选 manifest | `a42b53bf322d3f0ed39fa7a135edf7d12b5ce5292182bb5e491a01e11a9622f8` |
| 部署 ID | `20261201T060506Z-native-download` |
| USB | Linux `001:003`，VID:PID=`0471:a531`，最终仍 Attached、CDC 驱动已恢复 |
| 以太网目标 | `192.168.1.88:502`，单元 ID 1，MAC=`70-CA-4D-96-C9-F4` |
| 电脑网卡 | RTL8153，接口 8、Up 100 Mbps；`192.168.1.10/24`，ActiveStore，无网关、未改 DNS |
| 邮箱 | 真实 D100–D118 输入、D200–D211 输出；REAL32 高 word 在前 |
| 永久身份与供电 | CPU 序列号/固件身份未认证，24 V 独立供电事实未核实，不从运行结果反推这些字段 |

构建使用 WSL 内 MatIEC、Clang、LLD。原生 MAIN 将既有 fbBESS 的 202 B 分配区复用为紧凑的 113 B 状态，无新增持久 `.bss`；**不能按旧 AutoShop FB 成员表解释这段内存**。运行库明确继承本次设备读回的 baseline bundle，未冒称重新生成全部厂商组件。新程序与配置的具体构建/打包规则见[第二阶段记录](BESS_NATIVE_DEPLOYMENT_STAGE2_2026-12-01.md)。系统固件未替换。

新 native profile 的实际映射为 **D100–D118 输入、D200–D211 输出**。旧默认 monitor 使用的 D0–D18 REAL32 表不适用于这个应用，不能用旧监测配置解析新策略。此次完整 WSL 应用与执行验收只覆盖本设备、既有模板和此 native profile，不外推到其他机型、任意 ST 工程或系统固件。

## 下装、读回与实际执行分别验收

1. 通过 Linux 原生 USB 传输 18 个候选文件，结果 `transfer-acknowledged`。没有自动重试或重连重放。ACK 仅是传输结果。
2. 独立上传 17 个执行/配置文件，全部与候选逐字相同，结果 `file-verified`。`project.hcpp` 为五字节 `Empty` 源码恢复标记，没有计入这 17 个文件的独立核验。
3. 起初虽然 GCM raw1，但新 D 邮箱发布值仍为 0，不能据此声称新 MAIN 已扫描。统筹随后显式 STOP raw0、RUN raw1 各发一次，并独立读取到匹配状态，两个结果均为 `state-confirmed`。
4. 模式切换后，D200 输出发布序号独立观察为 **3050 → 3056 → 3062**，随后完成逐输入序号匹配的策略输出验收。新程序实际执行由这些业务结果支持，CPU永久身份仍未认证。

这组结果只覆盖本次设备、本次来源和继承配置，不把某个字段或符号的全部厂商语义外推为已验证规范。候选在部署前冻结的 `runtime_abi_verified=false` 等标志保留原样；本次运行成绩由新的机器记录关联，不倒改构建候选。

## 39 帧真实 PLC 策略结果

输入顺序为 Vpu、Pline、Qline、loading、SOC、Pess、Qess；功率为 pu，SOC/负载率为比例。下表为实际 PLC 读回值。

| 场景 | mode | Pcmd | Qcmd | 结果 |
| --- | ---: | ---: | ---: | --- |
| 正常 | 0 | 0 | 0 | 通过 |
| 低压 Vpu=0.94 | 1 | 0 | 0.3000001609325409 | 通过 |
| 正向过载 Pline=1.2、loading=1.1 | 2 | 0.16855239868164062 | 0 | 通过 |
| 反向过载 Pline=−1.2、loading=1.1 | 3 | −0.16855239868164062 | 0 | 通过 |
| SOC=0.11，禁止继续放电 | 0 | 0 | 0 | 通过 |
| SOC=0.89，禁止继续充电 | 0 | 0 | 0 | 通过 |
| 输入帧 valid=false | 0 | 0 | 0 | output-valid=false，通过 |
| 低压输出后停止更新 130 ms | 0 | 0 | 0 | 名义 100 ms 超时策略生效，通过 |
| 最后禁用帧 seq=39 | 0 | 0 | 0 | enable=false、valid=true、output-valid=false，通过 |

超时用例只证明停止输入 130 ms 后已清除有效位并归零，没有测出真机精确 100 ms 边界。PLC任务名义周期为 5 ms，尚无硬实时最坏时限、CPU占用或抖动验收。

电脑另用一个合成 pu 测量模型执行 30 步、每步 20 ms。每步读取真实 PLC 的 Pcmd 更新模型，线路负载率从 **1.1 降至 0.950000577358256**。它证明本次“PC合成测量 → 真实网口 → PLC策略 → PC模型反馈”闭环，不是真实仿真机硬件、电网或变流器运行成绩。

验收结束时 **PLC 保持 RUN，邮箱控制禁用，Pcmd=Qcmd=0**；本程序未驱动物理 I/O。没有为结束测试隐式 STOP，也没有替换系统固件。

## 原始证据与范围

以下路径均位于本机 `.plcidf/bess_supervisor/`，原始厂商文件和完整报文保持私有。表中为公开所需的结果记录和哈希。

| 相对路径 | SHA-256 | 事实 |
| --- | --- | --- |
| `20261201T060506Z-native-download/operation-result.json` | `bf9ce9e80dc568d67feb1ab657700554e8d97ffb805ad5dc9baa2ce6e215609e` | 18 文件传输取得关联 ACK |
| `20261201T060621Z-native-readback/operation-result.json` | `ac5d717cf832f0c9b2d2b65f0246a8015cfcf852a1a895df92e7b67b5b54e471` | 独立 17 文件全部相同 |
| `20261201T060810Z-native-mode-cycle/stop.json` | `9e2e7509c71ec5e8e0ae6e14a2cfabe7965148b9b51dd1d9a15123622329b9e8` | 一次 STOP 及独立 raw0 状态确认 |
| `20261201T060810Z-native-mode-cycle/run.json` | `9e8ade6a702e461f527917e0dfb3287983978bf138fc141d35c132ed11554a0a` | 一次 RUN 及独立 raw1 状态确认 |
| `20261201T060734Z-native-hardware/heartbeat-after-mode-cycle.json` | `5ceae1277a9b5af6a86edd0d8076eaba65f46a94565920d2a270f034e8a94859` | 发布计数持续变化 |
| `20261201T060734Z-native-hardware/acceptance-summary.json` | `2df5ac1c8d35db7c76c8f58ef4783cd839230d63d3cd899495517b4f7f69da76` | 39 帧通过、超时、30 步模型与最终状态 |
| `20261201T060734Z-native-hardware/hardware-release.json` | `98fbaa7b161967aae350d2f41d16f6519507c3702fb58dad29ec6221dd268887` | 源码、候选、部署、硬件成绩与最终现场状态汇总 |

新原生编译、打包、D 适配与部署工具的必要回归为 43 passed，另有 15 subtests passed；机器报告 `.plcidf/bess_supervisor/native-final-tests.xml`。当前私有 `20261201T060734Z-native-hardware/endpoint.toml` 已关联本次 IP、D100/D200、源码/构建/部署/目标；验收结束消费序号为 39，明确的新测试须使用后续新序号，不能重放旧帧。

当前只读查看 12 个邮箱输出 word 可使用：

```bash
.venv/bin/python tools/easy521_d_control.py read \
  --host 192.168.1.88 --d 200 --count 12 --timeout 2
```

该命令只读取；不要把任意后续读取的值自动绑定到本次验收结果。重新接线、改变地址、构建或部署后应建立新的记录。真实仿真机接入、目标身份认证、24 V 独立核验、硬实时性能和物理执行器联锁仍需各自验收。
