# 同一个计数值如何在函数、功能块和主程序之间传递

这个纯内存工程每 20 ms 扫描一次。函数 `Advance` 通过 `VAR_IN_OUT` 直接更新调用者的 `COUNTER`，再把新值返回给 `StepN`。功能块 `Indicator` 读取 `StepN`，每逢 10 的倍数翻转通过读写参数连接的 `HEARTBEAT`，同时把本次计数输出到 `Last`。

## 实时观察

安装本机 MatIEC 工具链后，在本工程目录运行以下命令。

```sh
plcidf check --json
plcidf edit --live --trace --sample-ms 100
```

选择主程序中的 `Advance` 和 `Indicator` 调用，查看实参与引脚的对应关系。实时采样会跳过部分扫描。关闭实时编辑后，运行以下命令逐扫查看场景 `two_toggles`。

```sh
plcidf edit --verify --trace
```

| 扫描序号 | COUNTER、StepN 和 Last | HEARTBEAT |
| ---: | ---: | --- |
| 1 | 1 | 假 |
| 9 | 9 | 假 |
| 10 | 10 | 真 |
| 19 | 19 | 真 |
| 20 | 20 | 假 |
| 21 | 21 | 假 |

## 试改一次连线

先核对基准，再在草稿中把 `Indicator` 的 `Lamp` 引脚从 `HEARTBEAT` 改接到 `SpareLamp`，与基准对比。第 10 次扫描起会出现差异，备用变量翻转，原输出保持为假。撤销后也可以将 `Advance` 的 `CountN` 从 `COUNTER` 改接到 `SpareCount`，此时第一次扫描就能看到差异。保留原始场景，试验后撤销修改。

程序没有物理输入输出。所有变量初始为 0 或假，无 RETAIN。固定步长为 1，计数到 2147483640 后回到 1，避免整数溢出并保持完整的 20 扫亮灭周期。更改任务周期只改变实际间隔，翻转所需的扫描次数保持不变。
