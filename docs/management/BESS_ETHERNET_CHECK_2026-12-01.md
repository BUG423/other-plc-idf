# Easy521 ETH1 电脑侧连接检查（2026-12-01）

用户报告已将 PLC 的 Ethernet 1 经网口扩展设备接入电脑。本轮只读取 Windows/WSL 网卡、地址、路由、邻居和即插即用设备清单，没有改 IP、禁用网卡、安装驱动、访问 PLC 寄存器或发送设备写指令。

## 当前结果

- Windows `Get-NetAdapter -Physical` 只列出 MediaTek Wi-Fi 网卡，没有有线以太网适配器。
- `Get-NetAdapter -IncludeHidden` 和当前即插即用网络设备列表同样没有 USB/RJ45 有线网卡；WSL 只有回环与虚拟 `eth0`。
- Windows 枚举到通用 USB/SuperSpeed 集线器，状态正常，但不能仅凭清单确认它们对应用户的哪一件扩展设备，也不能把“集线器出现”提升为“网口功能已经被识别”。
- 未确定 PLC IP，没有进行 TCP 扫描或 Modbus 请求。当前无法验证电脑到 PLC 的网线链路或 PLC 服务。

当前阻碍是**电脑端未枚举到可用的物理以太网适配器**，尚不能断定扩展坞、网线或 PLC 网口损坏。即插即用列表另有 ROOT USB 错误设备；没有证据将其归因于这次网口扩展设备，不据此安装或替换驱动。

## 下一步

重新插接扩展设备到电脑支持数据传输的 USB 端口；若该扩展设备有独立供电，接好其配套电源。重新连接后再次核对网卡枚举，取得适配器型号/硬件 ID 后再判断驱动问题。网卡出现后，依次检查有线 Link、确认 PLC 地址、核对路由并发起有界只读协议验证。

## 证据与范围

私有记录目录：`.plcidf/bess_supervisor/20261201T050909Z-network/`。原始记录保留本机接口细节，不原样公开无关设备信息。

| 文件 | SHA-256 |
| --- | --- |
| `network-inspection.json` | `33436eff87c9cd3fa2abd1b0fc125c999d6a44e04fbaf345a044aab71d1b7fab` |
| `usb-network-inspection.json` | `5009bef2b586ffd4752c9915637a9789a237b995300d7299f6a8a9a272df8b7e` |

当前参考 Python 源码 SHA-256 为 `49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c`；本轮没有构建或部署，build/deployment/PLC 身份均为 unknown。主机网卡枚举结果不能代替设备状态、程序执行或控制结果反馈。此前 USB、ST 和回环结果仍以[此前验收记录](BESS_PLC_STATUS_2026-12-01.md)为准。
