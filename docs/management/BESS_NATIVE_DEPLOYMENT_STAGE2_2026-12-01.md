# BESS 第二阶段：真实网口、应用备份与原生候选（2026-12-01）

本阶段接续[首阶段交付](BESS_PLC_STATUS_2026-12-01.md)和[首次网卡检查](BESS_ETHERNET_CHECK_2026-12-01.md)，原报告保留其当时事实。用户随后授权完全覆盖现有应用；这不将此前未完成项改写为成功。本阶段的构建、链接、打包仍在 WSL 执行，不调用 Windows 编译器或 GUI。

## 真实以太网已经读通

电脑已识别 Realtek RTL8153 USB 网卡，接口 8，硬件链路 Up、100 Mbps。主机在该接口的 ActiveStore 配置为 `192.168.1.10/24`，未设置网关，未修改 DNS；目标 `192.168.1.88:502` 的 ARP MAC 为 `70-CA-4D-96-C9-F4`。

Windows 绑定接口 8 发起 FC03，读取 D0 得到 0；WSL 独立发起相同的有界读取也得到 0。WSL 原始请求 `000100000006010300000001`、响应 `0001000000050103020000`，无自动重试、无寄存器写入。这证明当前真实链路和该目标的 Modbus TCP 服务可读，不是仅接受 TCP 的假连接。

FC43 Read Device Identification 请求收到 `01 ab 01` 异常（Illegal Function）；不能据 FC03 成功补写型号、固件、序列号、CPU模式或应用身份。D0=0 也不是策略输出验收。PC 合成测量→新 ST→控制结果链仍须新程序实际运行后验证。

私有原件位于 `.plcidf/bess_supervisor/20261201T052851Z-typec-dock/`，只公开相关接口与报文，不复制无关主机网卡、邻居和设备清单：

| 证据 | SHA-256 |
| --- | --- |
| `dock-inspection.json` | `d71ce39b67e8c7e154c066eebc83a975200f6c52d08b12bf280910702f67f2fa` |
| `host-static-config-execution.json` | `6369f3e0cccdbeeec3549d0a161c2c8f98d0da5458cfd0ae8292d30eccf2e398` |
| `modbus-samesubnet.json` | `630090c7d8ec89fce2bcf7ecbb0716653c3892694f034f50df5e0e0e312634bf` |
| `wsl-modbus-d0.json` | `a1c9dd9a6e706031d17be9ca5b33b3a09833b6b2c0784ae14bc8dabdd974fb33` |
| `modbus-device-identification.json` | `1ecfcdeed98793e428532a916b6dff95590b89eaef09f0cb72cb72c71db27342` |

## 新会话完整读取当前应用

05:49:50–05:49:53 UTC，USB 新枚举 `001:003 / 0471:a531`，以一次明确的新会话完成 17 个应用/配置文件上传读取，保存在 `.plcidf/bess_supervisor/20261201T054554Z-usb-backup/baseline/`。主机会话报告 `backup_complete=true`、`read_file_count=17`、worker returncode=0、驱动和节点恢复成功。336 个文件协议事务均为此次读取，没有应用/变量写入、CPU控制或自动重放。

读取前 GCM 为 raw1，厂商静态解释 RUN，仍未完成设备状态语义校准或 CPU/应用身份认证。它是本次新观察，不覆盖首阶段 raw0 和先前文件读取失败。当前备份的源代码、原构建与原部署 ID 未知。

| 备份对象 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `userprog.foid` | 215 | `d9c619c476576213030c0e3013ff05f44d576e129e95513c1ab80aedea594396` |
| `varsinfo.foid` | 173 | `cf47c37124e4ae0acab0f0f1a2415495a8d12b265a90f8676d82b3c8f6dbf603` |
| `symbol.sym` | 218 | `1852d6682398014c33e51596b38fac7bf976c3c3b5f6477670662c7d03a7e2fb` |
| `stprog.o` | 143980 | `d7d70f859a3a43819a29975e0f1eb6cfbdcd4adb34a805c206e9fa02465c119a` |
| `stuserprog.o` | 4460 | `ae2e67b99e2b87d935a0dd899f4e6507ba1a3f16418b47c08c7b51e6051e65a4` |

该批 `backup-summary.json` SHA-256=`f27fb46cffaa4ba4577b8624c6165563d5731ef6692a8fb31d3726641e6a2beb`；`host-session.json` SHA-256=`b1825f14ce9bb3d21b6b4eeb0f2990ea69081af57c9c449ef7946abc26d26a1f`。17 份完整原始内容保持私有，仓库公开路径、哈希、必要结构与结论。

## 工程与应用模板审计

仓库原 DEV、BENCH、TEST 均仍有 `STTemp/MAIN.o` 和 `STTemp/SBR_001.o`。DEV MAIN 为 ARM ELF32、34284 B，SBR 为 ARM ELF32、1792 B；这些是原厂编译证据输入，不应说成不存在二进制。TEST 的部分最终 `Temp/stuserprog.o` 为 i386 模拟器对象，不能用于 ARM 设备应用。

旧固定探针 pipeline 不能原样用于此次完整控制器：DEV 的 GVT、VarsInfo、Config、Output 与旧接口部分相同，但 `Temp/userprog.foid`、`symbol.sym`、地址 CSV 哈希不同，`ILIndex.idx` 和 12 个 `Temp/DownLoad` 缓存缺失。TEST 虽保有 12 配置，其程序与变量缓存存在跨版本关系，不能把它们混入 DEV 并声称属于同批构建。原工具的固定 guard 保留，拒绝这些差异是正确行为。

新鲜设备备份经过已验证的压缩 FOID 归一化后，变量分配 payload 与 DEV `VarsInfo.vi` 完全相同，项目 UUID 一致，56 B 指令 payload 与 DEV `Output.prg` 完全相同。索引 payload 均为 112 B，唯一差异位于字节 100–103：设备只有非空 `(16,0)、(19,1)、(24,2)`，DEV 另外有 `(25,3)`。

新打包器默认要求索引完全一致，并据此拒绝上述差异。统筹明确选择 `--index-policy inherit-device-index`：只接受这一已观察的精确差异，保留设备索引原始字节，记录两侧哈希和差异偏移；不猜测这些索引的运行时含义。新 MAIN 内的 MatIEC FB 由本地代码处理，不依赖原厂额外 FB 索引，最终仍须目标运行验收。

## 独立的新打包路径

[prepare_bess_native_application.py](../../tools/prepare_bess_native_application.py) 使用独立 schema `plcidf.bess.native-application-candidate.v1`。它消费完整原生 BESS 构建报告、同一工程的分配文件和显式设备备份目录，创建新私有候选目录，不修改旧工程、历史 guard 或原始设备备份。

准备的 18 文件集合按此前观测顺序为 `project.hcpp、userprog.foid、stprog.o、stuserprog.o、symbol.sym、varsinfo.foid` 加 12 个配置。`project.hcpp` 使用厂商已有 `Empty` 五字节无源码标记；主机保存新源码。两个 ST 对象来自本次编译/链接，其他 15 个文件继承本次设备快照原字节。选择目录本身不会自动认证设备或会话，来源仍需与备份报告单独绑定。

工具检查构建源链、项目关联、对象架构和入口、FOID/UUID/分配关系，以及最终两个对象中 31 个新 D100–118 / D200–211 邮箱符号与审计报告的绑定。新地址依据已观察的 D 字符号样本推导，不能提前称为真机已验证。文件、输入快照和 manifest 均以只读新文件保存，漂移或中断保留失败目录，不能覆盖后重用。

新原生编译正在改用无新 `.bss` 的持久状态方案，并复用设备旧 `stprog.o` 中的运行库代码作为明确的 baseline bundle。独立 `_SysLib.o/_STCLib.o` 文件在当前环境未找到，不能把这种复用说成复现了独立原厂库链接链。新候选的 MAIN ABI、状态生命周期、运行库调用、实际任务周期和 D 区别名仍需目标证据。

本阶段的最终候选标识、部署动作、独立文件读回、CPU状态及以太网策略结果必须逐次记录。仅生成 18 文件集合不自动提升 `runtime_abi_verified`、`device_executed` 或 `downloadable`。本文当前记录到候选准备阶段，未声明本次新 ST 已经烧录执行。
