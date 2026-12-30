# PLC-IDF 架构与项目规范

PLC-IDF 把一个应用的源码、配置、目标和场景放在同一目录。开发者从一个命令入口构建、部署、启动和观察。目标决定如何生成完整应用、怎样下装、怎样确认以及能采到什么。控制程序在设备端读输入、按用户指定策略运算、写输出。开发电脑可以随时退出监视。

这一划分参考 [ESP-IDF 构建系统](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/build-system.html)的 SDK 路径、独立工程和构建目录，以及 [idf.py 命令入口](https://docs.espressif.com/projects/esp-idf/en/latest/esp32c3/api-guides/tools/idf-py.html)的任务组织。PLC-IDF 的目标和操作语义以本项目的清单及回执为准。

## 开发者入口

| 命令 | 内置 `open-linux` 工程 | 设备工程 |
| --- | --- | --- |
| `init` | 使用 `--template` 选择通用示例 | 用 `--target <id>` 建立[设备工程骨架](usage/ADAPTER_INIT.md) |
| `targets --json` | 展示本机能力与工程配置 | 展示声明的操作、预览所缺步骤及骨架标记，不加载设备代码 |
| `dev` | 构建、部署和启动独立本机进程，返回浏览器地址 | 离线编辑，`--execute` 只调用受信适配器的 `monitor` |
| `dev --verify` | 编译并逐帧回放工程场景 | 临时使用 MatIEC 验证兼容 ST，原目标保持不变，适配器不执行 |
| `deploy` | 提供步骤预览，不要求工具链已安装 | 核对能力、参数和路径，不加载适配器 |
| `deploy --execute` | 新建构建快照，安装本机 release 并启动限时程序 | 逐步调用受信适配器的构建、下载及启动操作，可能写入设备 |
| `deploy --execute --watch` | 将只读窗口绑定到新进程 | 要求确认目标、应用摘要、会话和源码，详见[部署契约](usage/ADAPTER_WORKFLOW.md) |

`--no-start` 可在下装后结束流程，与 `--watch` 互斥。设备自身下载后的启动行为由具体型号决定。`dev` 退出只回收该服务创建的本机进程。`deploy --execute --watch` 的观察服务退出时不会发出停止命令。本机进程仍受 `--duration` 时限约束。所有监控均不承担控制策略计算。

### 本机编译超时

`open-linux` 为 ST 编译（`iec2c`）、C 编译器版本查询（`cc-version`）和 C 编译（`cc`）分别设置 60、10、60 秒上限。超时时，`build --execute` 和 `deploy --execute` 返回退出码 124，JSON 报告包含 `error_code="E_TIMEOUT"`。单步构建看 `stage`，部署看 `steps` 中的构建步骤。保留本次构建目录中对应阶段的 `.log` 和源码摘要，便于区分语法问题和工具超时。失败的构建不生成 `build.json`，不会继续安装或启动。

## 如何接入不同型号

先列出能独立验证的操作，再选择实现方式。拥有离线编译器、完整应用格式和下载接口时，可以不启动厂商图形软件。厂商只提供命令行或自动化接口时，适配器可以封装它们，仍需安装并授权相应工具。只有数据访问时，可以单独声明 `monitor`，使用 `watch --interfaces --execute` 看点位。不能根据寄存器读写能力推断应用下载、CPU 启停或固件更新能力。

每个目标的实现和证据留在应用目录。若目标无法独立产生或确认完整应用，SDK 支持继续编辑、做本机验证和交换 PLCopen XML。具体机型能否导入、编译和下装，须用该型号的工具与设备验证。

## 职责划分

```mermaid
flowchart TB
    subgraph SDK[公共 PLC-IDF SDK]
        CLI[统一 CLI]
        CONTRACT[项目清单 / 检查 / 场景验收]
        HOST[MatIEC 本地编译与扫描运行时]
        EXT[项目适配器进程接口]
        CLI --> CONTRACT
        FLOW[工作流与交接检查]
        CLI --> FLOW
        FLOW --> HOST
        FLOW --> EXT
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

### 代码分层

| 位置 | 单一职责与边界 |
| --- | --- |
| `cli.py`、`config.py`、`targets.py` | 解析参数、定位唯一工程、选择目标，拒绝目标冲突 |
| `project.py`、`open_project.py`、`open_contract.py` | 清单、任务和类型校验。本机模板、LD 导入和临时回放使用相同的内存清单构造函数 |
| `workflow/local.py`、`workflow/adapter.py` | 分别检查本机 release 和设备完整应用，传递同一次构建的身份 |
| `workflow/deploy.py`、`workflow/scaffold.py` | 选择工作流、连接本次运行的观察器，以及生成初始设备工程 |
| `backends/`、`project_adapter.py`、`adapter_runner.py` | 本机执行和受信项目子进程。只有在明确执行时加载适配器 |
| `editor.py`、`edit_*.py`、`plcopen_*.py` | 解析与变更草稿、校验交换结构。保存和启动是两个独立动作 |
| `watch.py`、`watch_server.py`、`viewer/` | 验证采样身份、提供本机网页并显示采样。浏览器无法指定设备命令 |
| `verification.py`、`tests/`、`tools/` | 逐扫描验收、故障反例、安装包和浏览器回归 |

## 一个应用一个目录

```text
plc-idf/                         公共 SDK checkout
├── src/plc_idf/
├── examples/
├── tools/
└── projects/                    应用工程区，公开 ez521-bess，其他默认忽略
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

本地现场项目收纳于 SDK 根目录的 `projects/`，仅 [EZ521 BESS](../projects/ez521-bess/README.md) 随仓库公开，其他默认忽略，也不打入公共发行包。它仍是通过项目清单引用 SDK 的独立应用，不混入 SDK 源码；仓库外项目同样兼容。

目录名可以随应用调整，所有清单路径必须留在应用根目录内。构建目录不能包含源码或适配器。现场数据文件只记录北京时间时间戳、实际输入和输出；目标状态诊断通过监控响应提供，不扩展设备数据文件。多个设备各自保留一个文件。

开发时可用 `export PLC_IDF_PATH=/path/to/plc-idf` 明确 SDK checkout；安装后的发行包也可直接使用。`plcidf -C /path/to/application ...` 或操作命令的 `--project` 选择应用。构建输入来自应用清单，SDK 不自动把自身目录当成应用。

`.plcidf.toml` 是兼容保留的可选 TOML 入口，目前不提供设备参数或额外授权开关。有效源码、目标和任务配置以 `plcidf.json` 为准；适配器参数通过应用自己的配置或 `--options FILE.json` 传递。编译器位置可用 `--toolchain-dir` 或 `PLCIDF_OPEN_LINUX_TOOLCHAIN` 指定。

## 项目清单

内置 `open-linux` 项目由 `plcidf init` 创建，使用 schema2，约束固定 MatIEC 编译目标、周期任务和内存信号。模板有 `counter`、`motor`、`structured` 和 `bindings`。模拟量滞回示例见 `examples/open_linux/analog_hysteresis`。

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

`target.id` 是项目自己的标识，不会启用某个内置厂商后端。初始模板的 `target.scaffold=true` 表示所有入口均为占位。完成接入后请删除该标记，`operations` 仅声明已经实现的操作。`check` 验证路径、文件和清单结构，并计算输入摘要，不加载适配器、不编译、不探测设备。ST 语义和任务配置由所选目标的真实编译器验证。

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

单步命令的 `options` 可包含项目自己的设备选择、会话超时等字段。CLI 对 `manifest/source/build_dir/cycle_ms/run_id/duration/sample_ms` 的显式值也传入此对象，选项文件里的同名值优先。多步 `deploy` 使用[按操作分组的选项](usage/ADAPTER_WORKFLOW.md)，禁止覆盖本次部署的输入和身份。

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

[IEC 61131-3 的语言定义](https://www.plcopen.org/download_file/force/421f2ec3-d126-4620-8bf6-b8759ab90d54/342/#page=10)将 ST 和 LD 分别列为文本语言与图形语言。本项目选择 ST 为编辑主文件，按语法、数据类型和控制流生成可编辑网络。能确认语义的图形改动写回同一份草稿。未知厂商指令需要显式声明，无法保证语义的结构应保留原文或报错。图形和源码同步不能证明某条语句在某次扫描中执行过。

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
