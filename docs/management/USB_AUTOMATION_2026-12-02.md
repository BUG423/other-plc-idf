# USB 自动准备交付与真实只读验收（2026-12-02）

本轮完成 Easy521 原生 USB 入口的自动主机准备：本地校验 → 唯一设备识别 → 按需共享/附加 → 当前用户权限核验 → 受控 CDC 会话 → 原始协议结果。首次 Windows 策略安装由工具自动触发正常 UAC，日常不要求人工打开 PowerShell 输入 usbipd 命令。

## 已交付能力

`plcidf usb status` 只读 Windows 机器接口和 Linux sysfs；`setup/ensure` 默认只预览，显式执行才修改主机。自动模式每次重新发现唯一在线 `0471:a531`，显式 BUSID 则严格绑定，不回退到其他设备。多设备或导入歧义停止，不任选目标。

四个原生命令入口已接入自动准备，见[使用说明](../usage/USB_AUTOMATION.md)。缺少有效本地候选、文件读取输出路径或独立核验目录时，先返回本地错误。业务操作最多发起一次；准备或写入结果未知时保留 unknown，不重放或自动接着下装/RUN。

## 真实主机与查询结果

| 项目 | 本次证据 |
| --- | --- |
| Windows | usbipd-win 5.3.0；当前产品 BUSID `6-2`，产品号 `0471:a531`；不是从旧 `1-1` 地址推定 |
| 自动共享 | 标准用户由助手触发一次 UAC；精确 `Allow / AutoBind / 0471:a531` 规则已新增并独立读回 |
| Linux 权限 | `/etc/udev/rules.d/70-plcidf-easy521.rules`，仅该产品 `0660/dialout`；原用户无需重新登录即可访问节点 |
| 自动原生读取 | 省略 `--linux-device` 执行一次 gcm-state 查询；自动准备到 `001:004`，收到关联原始值 `0` |
| 驱动处理 | 本次会话释放控制接口 0，读取前确认数据接口 1 可用；结束 release 与 reattach 均为 0，之后两接口仍由 cdc_acm 绑定 |
| 幂等核对 | 再次 ensure 只有只读 windows-state，`host_change_possible=false`，未重复附加或权限修改 |

原始值 0 仅按既有 GetGCMState 映射静态解释为 STOP；本轮没有发送 CPU RUN/STOP、变量控制或应用下装，未新增策略执行成绩。产品描述符与连接位置不等于 CPU 永久身份或程序认证。

## 失败事实与修正

首次 setup 已完成 Windows 策略与附加，但 Linux 脚本经过 WSL 默认 shell 时变量提前展开，结果保持 unknown。随后独立读取确认规则文件不存在，改用 `wsl.exe --exec` 直接传递 Bash 脚本，并通过只读参数探针确认变量完整；修正版规则安装与权限核验成功，原失败记录保留。

该轮还观察到同一远端 `00060002` 的两条导入记录。自动入口因 Linux 歧义停止，尚未发出 PLC 协议请求。统筹只对已核对的本轮目标进行一次显式 Windows detach，稍后独立确认解绑完成，再清理本轮已创建的残留 vhci 端口；没有清理其他 USB 产品或重放业务指令。新会话重新附加后，完成上述唯一一次真实原生查询。这不是默认状态检查会自动强制恢复全部异常的承诺。

## 软件与安装验证

Linux 发现/编排 82 项、Windows 助手 7 项、自动 CLI 定向 9 项均通过；既有驱动、应用协议、读取与 CLI 的必要回归通过。PowerShell 测试改用临时脚本文件运行，避免 WSL 长 EncodedCommand 参数限制，未更改系统执行策略。

最终 sdist → wheel → 仓库外新环境安装通过：59 份资源与源码字节一致，USB 三个入口帮助可用；setup/ensure 与原生预览在禁止 interop、sysfs 发现、libusb 和子进程的条件下通过。此安装成绩不代表所有 native 研究编译工具均已完整分发。

本轮私有记录统一位于 `.plcidf/usb_automation/20261202/`：`setup.json` 保留首次失败，`ensure-linux-fixed.json`、`automatic-gcm-read-final.json`、`linux-after-read.json`、`ensure-idempotent.json` 和 `distribution-final.json` 记录后续结果。目录资料归位另见[迁移记录](REPOSITORY_LAYOUT_2026-12-02.md)，旧真机记录和历史原始文件没有被覆盖。
