# Easy521 储能联合控制

START.cmd 默认打开在线调试。现场仍为 joint v2。实验 v4 能从 PLC 读取 ST 符号目录和编译期已映射的点位，换电脑后可直接使用。本包不会升级 PLC。可按名称或地址搜索、查看相邻采样变化、冻结画面。按设备 MAC 匹配本地点位表，支持查看已映射的扩展模块和全局变量。点击端子查看原始值和趋势，展开 ST 源码可按变量或数组定位。通过 Type-C 读取 CPU、系统位、共享网口配置、运行变量和 D200–211、D220–251、D1000–1171。寄存器为原始字，可能保留旧数据。采样约半秒一次，可能漏掉短脉冲。详见[端子映射和 ST 调试](demo/DEBUG.md)。未配置的点位和未采集的变量没有实时值。窗口只读，不执行强制或暂停。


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

## 编辑与导出控制图

在已安装 PLC-IDF 的仓库根目录运行 `plcidf -C projects/ez521-bess edit`。选择 CANDIDATE 实例查看优化功能块，切换 FBD 以编辑节点。工程入口 main.st 单独定义优化器及离线 MAIN。现场 C 适配器按顺序调用优化和安全功能块，实际通信及调度代码不在 ST 图中。

在工程目录使用以下命令导出两个功能块。仅供离线审查，保留原文件，避免用合并的回读文件覆盖 main.st。第一个命令要求已安装含当前仓库改动的 SDK。

```bash
python -c "from pathlib import Path; p=Path('application/variants/open_linux/bess_joint_pq'); Path('build').mkdir(exist_ok=True); Path('build/joint.st').write_bytes((p/'safety.st').read_bytes()+b'\n'+(p/'main.st').read_bytes())"
python -m plc_idf.fbd --flow build/joint.st build/joint.fbd.xml
plcidf ladder import build/joint.fbd.xml --output build/returned.st
plcidf ladder export build/returned.st --plcopen --output-dir build/joint-ld
```

图形编辑与 Type-C 只读调试独立运行。Windows 离线调试包只提供真机观察，不包含 SDK 编辑器。端子符号表和运行版变量发布要求见[调试说明](demo/DEBUG.md)。

## 工程入口

- [控制器](application/variants/open_linux/bess_joint_pq/main.st)和 [SOC 保护](application/variants/open_linux/bess_joint_pq/safety.st)由 [PLC 应用主循环](tools/bess_native_joint_client_main.c)调用。
- [模型](models/README.md)和 [Python 参考](python/ez521_bess/)用于核对策略。PLC 通过 NET2 主动读写仿真机，电脑仅旁路监视。
- [接口观测](target/WATCH.md)与 [交接记录](HANDOVER.md)保留各次验证范围。历史路径和下装步骤仅供参考，当前适配器仅支持只读监视。请勿直接在真实生产设备上套用演示配置。

现场运行数据、凭据、机型专用二进制和本机构建目录不随仓库提供。克隆工程可用于阅读策略和演示监控，无法仅凭仓库复现厂商完整下装。
