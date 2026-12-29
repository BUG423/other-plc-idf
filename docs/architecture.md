# PLC-IDF 架构与项目规范

PLC-IDF 参考 ESP-IDF 的工程组织方式：SDK 提供公共工具链接口，一个应用在一个目录中声明源码、配置和目标。应用通过 SDK 路径或安装版本引用框架，构建产物与运行数据保存在应用自己的目录。

这一划分参考 [ESP-IDF 官方构建系统文档](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/build-system.html)中的 SDK 路径、独立工程和构建目录设计。PLC 的编译器、下载协议和运行接口依目标不同而变化，由项目适配器提供。

## 职责划分

```mermaid
flowchart TB
    subgraph SDK[公共 PLC-IDF SDK]
        CLI[统一 CLI]
        CONTRACT[项目清单 / 检查 / 场景验收]
        HOST[MatIEC 本地编译与扫描运行时]
        EXT[项目适配器进程接口]
        CLI --> CONTRACT
        CLI --> HOST
        CLI --> EXT
    end
    subgraph PROJECT[独立应用项目]
        SOURCE[ST 源码与指定控制策略]
        TARGET[目标编译 / 下装 / 监控实现]
        CONFIG[模型 / 配置 / 项目依赖]
        DATA[本设备唯一运行数据文件]
        SOURCE --> TARGET
        CONFIG --> TARGET
        TARGET --> DATA
    end
    EXT --> TARGET
    TARGET --> PLC[PLC 自主执行\n读取 → 计算 → 写回]
    PLC -.旁路监控.-> TARGET
```

公共 SDK 负责解析项目、命令分发、本地构建与验收、图形和模型静态工具。应用负责目标编译器与 ABI、应用下装、CPU 启停、通信协议、控制策略和设备侧重连。监控接口只读取状态和输入输出，不承担正常控制运算。

通信缺失、模型暂停或重新启动时，设备应用应结束失效会话，等待连接或重新启动应用，再基于新测量执行读算写。SDK 不重放未知结果的设备写操作，也不替应用增加业务锁。超时和结果未知必须如实报告。

## 一个应用一个目录

```text
plc-idf/                         公共 SDK checkout
├── src/plc_idf/
├── examples/
├── tools/
└── projects/                    本地私有工程区，整体 Git ignore
    └── application/             一个应用的唯一根目录
        ├── plcidf.json          唯一项目清单
        ├── application/main.st  控制程序
        ├── target/adapter.py    目标工具链与通信实现
        ├── config/              目标配置和参数
        ├── models/              应用原始模型
        ├── tests/               应用验收场景
        ├── build/               构建与下装输入
        └── data/device.csv      本设备唯一运行数据文件
```

本地现场项目收纳于 SDK 根目录的 `projects/`，由 `.gitignore` 整体排除，也不打入公共发行包。它仍是通过项目清单引用 SDK 的独立应用，不混入 SDK 源码；仓库外项目同样兼容。

目录名可以随应用调整，所有清单路径必须留在应用根目录内。构建目录不能包含源码或适配器。现场数据文件只记录北京时间时间戳、实际输入和输出；目标状态诊断通过监控响应提供，不扩展设备数据文件。多个设备各自保留一个文件。

开发时可用 `export PLC_IDF_PATH=/path/to/plc-idf` 明确 SDK checkout；安装后的发行包也可直接使用。`plcidf -C /path/to/application ...` 或操作命令的 `--project` 选择应用。构建输入来自应用清单，SDK 不自动把自身目录当成应用。

`.plcidf.toml` 是兼容保留的可选 TOML 入口，目前不提供设备参数或额外授权开关。有效源码、目标和任务配置以 `plcidf.json` 为准；适配器参数通过应用自己的配置或 `--options FILE.json` 传递。编译器位置可用 `--toolchain-dir` 或 `PLCIDF_OPEN_LINUX_TOOLCHAIN` 指定。

## 项目清单

内置 `open-linux` 项目由 `plcidf init` 创建，使用 schema2，约束固定 MatIEC 编译目标、周期任务和内存信号。它支持通用电机和计数器模板；模拟量滞回示例见 `examples/open_linux/analog_hysteresis`。

设备应用使用 schema3，以下为结构示例：

```json
{
  "schema_version": 3,
  "name": "application",
  "source": "application/main.st",
  "task": {"cycle_ms": 20},
  "target": {
    "id": "application-controller",
    "adapter": "target/adapter.py",
    "operations": ["build", "flash", "run", "stop", "monitor", "doctor"]
  },
  "build": {"directory": "build"}
}
```

`target.id` 是项目自己的标识，不会启用某个内置厂商后端。`operations` 只声明已经实现的操作。`check` 验证路径、文件和清单结构，并计算输入哈希；它不加载适配器，不编译或探测设备。ST 语义和任务配置由所选目标的真实编译器验证。

## 目标适配器契约

适配器提供一个入口：

```python
def execute(operation: str, request: dict) -> dict:
    # 调用本项目实际实现的构建、下载、启停或只读监控逻辑。
    # 返回对象必须含严格布尔类型的 ok，并说明实际执行范围。
    ...
```

SDK 传入的请求字段如下：

| 字段 | 含义 |
| --- | --- |
| `schema` | `plcidf.adapter-request.v1` |
| `operation` | `build/flash/run/stop/monitor/doctor` 之一 |
| `execute` | 显式执行时为 `true` |
| `read_only` | `monitor` 为 `true`，适配器须遵守只读约定 |
| `project_dir`、`manifest_path` | 应用根目录和清单绝对路径 |
| `source`、`build_dir` | 清单解析后的源码和构建目录绝对路径 |
| `target_id` | 清单声明的目标标识 |
| `options` | `--options` 的 JSON 对象和命令提供的选项 |

`options` 可包含项目自己的设备选择、会话超时等字段。CLI 对 `manifest/source/build_dir/cycle_ms/run_id/duration/sample_ms` 的显式值也传入此对象，选项文件里的同名值优先。路径含义由对应适配器明确约定。

返回值必须包含 `ok: true/false`，建议同时提供 `status`、`device_access`、源码与构建身份、实际结果和错误。编译通过、下载确认、CPU 运行和物理输出分别报告，不以其中一项代替其他项。

schema3 操作默认只预览请求，不导入项目代码。添加 `--execute` 后，SDK 在独立 Python 进程中调用适配器一次。`--timeout` 默认 60 秒，可设为 0 到 600 秒之间的正数；超时终止本地进程，结果保持 `unknown`，不代表远端设备未改变。这个进程边界提供超时隔离，不是对项目代码的安全沙箱。

适配器必须给设备操作设置自己的明确超时。设备异常后的自主恢复写在 PLC 应用里；USB 下装和旁路监控不成为运行时控制依赖。

## 本地项目的构建与运行

下面的流程在 Linux 或 macOS 本机编译与运行，不访问 PLC，也不使用任何厂商软件。先按根 README 安装工具链，项目路径和记录路径使用绝对路径。两个平台的命令、清单字段和记录结构相同；构建产物绑定宿主的操作系统与架构，Linux 产物是 ELF、macOS 产物是 Mach-O，跨平台不能互相下装。

每次 `build --execute` 都在构建目录下生成一个独立的 `build-<随机后缀>` 快照。`plcidf -C <项目> clean` 默认只预览会删除哪些快照；加 `--execute` 才删除。只有符合 SDK 命名且带构建清单或未完成构建特征的直接子目录才会被删除，其他文件、符号链接、已部署 release 和运行记录保持不变；引用了被删快照的构建指针会失效，需要重新构建。清理期间不要同时执行构建。

```bash
plcidf init /tmp/counter_demo --json

# 默认 build 只预览；execute 才调用真实编译器。
plcidf -C /tmp/counter_demo build --execute \
  --manifest /tmp/counter_demo/build-pointer.json --json

# flash 在本地运行时安装已校验的应用 bundle。
plcidf -C /tmp/counter_demo flash --execute \
  --manifest /tmp/counter_demo/build-pointer.json --json \
  > /tmp/counter_demo/deployment.json

RELEASE_PATH=$(python -c 'import json; print(json.load(open("/tmp/counter_demo/deployment.json"))["manifest_path"])')
plcidf -C /tmp/counter_demo run --manifest "$RELEASE_PATH" \
  --duration 10 --sample-ms 100 --json > /tmp/counter_demo/execution.json

RUN_ID=$(python -c 'import json; print(json.load(open("/tmp/counter_demo/execution.json"))["run_id"])')
plcidf -C /tmp/counter_demo monitor --run-id "$RUN_ID" --json
plcidf -C /tmp/counter_demo stop --run-id "$RUN_ID" --json
```

本地 `run/stop` 命令直接执行所指的本地进程操作，无需 `--execute`。schema3 操作仍需要该开关。本地构建默认位于项目 `build/`；运行状态位于 `.plcidf/runtime/`。本地验证器保存编译和逐扫描证据，设备运行数据的单文件规则适用于设备监控记录。

`verify` 把检查、真实编译、本地部署与场景回放连为一次有界验收。它检查虚拟 IEC 扫描时序下的程序逻辑，不验证硬实时截止时间或物理 I/O。

## 图形与模型工具

`plcidf watch` 将当前项目的 ST、逻辑网络和观测数据绑定到同一运行版本。`--run-id` 使用本地 `monitor`，`--verify` 编译执行场景，`--replay` 校验已有证据。schema3 项目仅在 `--execute` 时调用 `monitor`。网页只读采样缓存，浏览器不参与控制。采集范围与接入方式见[实时监视与回放](usage/WATCH.md)。

`plcidf ladder export` 默认转换组合布尔逻辑，`--extended` 支持有序布尔赋值、自锁、置位与复位，`--typed` 增加类型化运算、标准块和周期任务。`--plcopen` 通过[有序 LD 网络](usage/PLCOPEN_FLOW.md)交换分支、循环、数组、结构体和多个程序单元。这四种模式输出 SVG、PLCopen XML 和 JSON。`--structured` 单独输出 [PLC-IDF 结构化图](usage/STRUCTURED_LD.md)，按原顺序保留嵌套分支和循环，并检查从图重建的 ST。各模式的能力见 [ST → 梯形图](usage/ST_TO_LADDER.md)。厂商工具导入、编译和下装均需单独验收。

`plcidf model inspect` 静态解析指定 SLX 的 ZIP/XML、函数文本和引用结构，不安装或启动 MATLAB，也不执行模型回调。需要执行或重建的复杂模型关系会保留为未解析项。

## 验收边界

| 层次 | 可证明的内容 | 仍需另验 |
| --- | --- | --- |
| `check` | 清单和源码入口满足检查契约 | ST 编译和运行 |
| 公共单元测试 | 解析、接口、错误与受限输入处理 | 实际目标设备 |
| 真实 MatIEC / 本地运行时 | 编译后逻辑、扫描断言与本地监控 | 物理 I/O 和硬实时 |
| 独立发行包测试 | sdist/wheel 安装后可创建、验证和扩展项目 | 设备适配器的正确性 |
| 应用真机测试 | 指定源码、构建和设备的实际行为 | 其他机型与其他现场 |

公共 CI 只使用通用示例与合成夹具，不依赖现场模型、私有设备文件或 USB。应用对自己的真实构建、下装、上电自运行和通信中断恢复负责，并保留可复现的验收记录。

## 双向编辑和运行身份

`plcidf edit` 将 ST 保留为唯一工程源文件。图形操作提交网络和触点位置及草稿摘要，服务重新解析后只修改对应源码区间。编辑服务只允许保存到启动时选定的 ST，使用原始字节摘要检查外部修改。`watch` 始终只有只读页面与采样缓存。

`edit --verify` 使用工程清单和原始场景，在不同临时目录编译两版程序。对比过程检查场景摘要、任务周期、声明接口和扫描序列，再核对每帧读值。比较对象可以是已保存版与当前草稿，也可以是原程序与梯形图重建程序。结果仅覆盖该组输入和初态。

`edit --live` 仅重启自己创建的本机实例。已有运行或设备适配器均不接受页面启停请求。不具备设备源码对应关系时，使用 `watch --interfaces` 单独显示接口数据。参见[双向编辑](usage/EDIT.md)、[执行轨迹](usage/TRACE.md)和[梯形图导入](usage/LD_IMPORT.md)。
