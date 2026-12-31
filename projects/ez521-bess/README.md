# Easy521 储能联合控制

START.cmd 默认打开在线调试。可按名称或地址搜索、仅查看相邻采样变化、冻结画面。通过 Type-C 读取 CPU、系统位、共享网口配置、运行变量和 D200–211、D220–251、D1000–1171。寄存器为原始字，可能保留旧数据。采样约半秒一次，可能漏掉短脉冲。详见[端子映射和 ST 调试](demo/DEBUG.md)。未配置的点位和未采集的变量没有实时值。窗口只读，不执行强制或暂停。


[Windows x64 离线包](EZ521-Windows.zip) · [AI 接手说明](AI_HANDOVER.md) · [PLC-IDF SDK](../../README.md)

在 Windows 中下载演示包并完整解压。接好 Type-C，双击 CHECK.cmd 检查环境，双击 START.cmd 打开只读接口窗口。若下载整个仓库，先进入 projects/ez521-bess，再解压其中的 EZ521-Windows.zip。Windows 原生串口仍需真机验证。

已有 Git 时也可在 PowerShell 执行

```powershell
git clone https://github.com/BUG423/other-plc-idf.git
cd other-plc-idf
$env:PLC_IDF_PATH = (Get-Location).Path
cd projects/ez521-bess
Expand-Archive .\EZ521-Windows.zip -DestinationPath .\build\demo
.\build\demo\EZ521-Windows\START.cmd
```

## 工程入口

- [控制器](application/variants/open_linux/bess_joint_pq/main.st)和 [SOC 保护](application/variants/open_linux/bess_joint_pq/safety.st)由 [PLC 应用主循环](tools/bess_native_joint_client_main.c)调用。
- [模型](models/README.md)和 [Python 参考](python/ez521_bess/)用于核对策略。PLC 通过 NET2 主动读写仿真机，电脑仅旁路监视。
- [接口观测](target/WATCH.md)与 [交接记录](HANDOVER.md)保留各次验证范围。历史路径和下装步骤仅供参考，当前适配器仅支持只读监视。请勿直接在真实生产设备上套用演示配置。

现场运行数据、凭据、机型专用二进制和本机构建目录不随仓库提供。克隆工程可用于阅读策略和演示监控，无法仅凭仓库复现厂商完整下装。
