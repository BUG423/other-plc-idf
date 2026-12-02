# Easy521 USB 自动准备

原生 USB 命令现在会在执行前自动识别设备、附加到 WSL、配置当前用户访问权限，并在会话中临时释放和恢复 CDC 驱动。不需要手动打开 PowerShell 输入 `usbipd`。默认预览不访问设备或修改主机。

## 首次与日常使用

首次主机安装由统一入口完成：

```bash
plcidf usb setup --execute --json
```

工具仅为 USB 产品 `0471:a531` 安装 Windows AutoBind 策略和 Linux `0660/dialout` 规则。缺少 Windows 策略时会自动弹出正常 UAC；首次系统授权仍须由用户确认。Linux 规则通过当前 WSL 发行版的 root 执行，不改用户组、不要求重新登录。WSL 使用 `--exec` 直接传递脚本，避免默认 shell 提前展开变量。

日常原生命令省略 `--linux-device`，或填写 `auto`，便会自动准备连接。例如只读查询：

```bash
.venv/bin/python tools/read_easy521_usb_runtime.py \
  --transport linux-native --profile gcm-state --execute
```

| 入口 | 业务操作 |
| --- | --- |
| `tools/read_easy521_usb_runtime.py --transport linux-native` | 一次固定运行状态查询 |
| `tools/read_easy521_usb_memory.py --transport linux-native` | 一次固定数据查询 |
| `tools/easy521_application_usb.py` | 独立文件读取、显式 RUN/STOP、既有候选下装 |
| `tools/bess_application_deploy.py` | BESS 候选下装或独立文件核验 |

每条命令先完成本地参数/候选检查，再准备主机，最后只执行一次业务操作。读取应用文件必须提供新的 `--output-path`；BESS 独立核验必须提供新的 `--readback-dir`，这些条件在主机准备前检查。显式指定 `BUS:ADDRESS` 保留原有低层方式，不隐式共享、提权或接管驱动。

## 预览和只读检查

```bash
plcidf usb setup --json
plcidf usb ensure --json
plcidf usb status --json
```

前两条只生成计划；`status` 只读取 Windows `usbipd state` 和 Linux sysfs。单独准备连接可使用 `plcidf usb ensure --execute --json`。`--timeout` 限制整次主机操作，范围 1–120 秒；具体 USB 查询/文件事务继续使用各自明确的传输和会话期限。

状态区分 `host_node_ready`（当前进程可读写节点）、`native_ready`（所需接口未被驱动占用）和 `managed_session_ready`（可以由受控会话临时释放并恢复 CDC 驱动）。CDC 正常占用时可能只有最后一项为真；主机准备成功不等于 PLC 已计算或执行控制策略。

## 选择与结果边界

自动模式只接受唯一在线的 `0471:a531`，换端口后重新发现当前位置；同型号出现多台或 Linux 导入存在歧义时拒绝任选。使用 `--busid` 时必须精确匹配，不在该位置就停止。USB 产品号、位置和序列字符串不替代 CPU 永久身份或当前程序认证。

已共享/已附加的设备不重复 bind/attach。未知结果立即停止，不自动重放主机动作或业务写入；后续只读状态不会倒改先前的 unknown。实际操作报告关联 `host_prepare`，业务 ACK、状态读回、文件核对和策略反馈继续分别报告。

规则来源：[usbipd AutoBind 策略](https://github.com/dorssel/usbipd-win/wiki/New-design:-policies)、[WSL USB 官方说明](https://learn.microsoft.com/en-us/windows/wsl/connect-usb)。实现：[USB 编排](../../src/plc_idf/usb_automation.py)、[Linux 发现与规则](../../src/plc_idf/usb_linux.py)、[Windows 安装助手](../../plc/tools/setup_easy521_usb_host.ps1)。
