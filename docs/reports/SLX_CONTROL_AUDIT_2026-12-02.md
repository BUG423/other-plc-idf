# SLX → Python → PLC 控制策略静态审查（2026-12-02）

本报告以用户提供的新 SLX 内嵌 MATLAB Function 文本为来源，审查现有 Python 与 ST 的控制策略完整性，并区分控制器、仿真场景、储能等效对象与电路。适用于本仓库当前 BESS supervisor；不是其他机型、真实逆变器或完整电网模型的验收。只使用 ZIP/XML、Python AST、文件哈希和逐段代码审阅，没有安装或执行 MATLAB，没有启动原 Python GUI，没有修改 SLX/Python/ST，没有访问设备。

**结论：没有发现新 SLX 的控制器算法在现有 Python 或 Easy521 ST 活跃有效扫描路径中被遗漏或改写。** 35 个控制参数逐值相同，控制函数实际使用其中 34 个；20 维延迟状态、辨识式、模式优先级、严格比较边界和输出限幅均有对应实现。Python 与 PLC 尚不能据此称为原 SLX 的完整电路仿真：场景发生器、储能动态、测量链和电气网络属于别的模型部分。现有软件测试中的简化馈线不能提升为原电路或实物证据。

## 1. 来源、定位方法和证据范围

| 材料 | SHA-256 | 审查角色 |
| --- | --- | --- |
| `data/ieee33_bess_adaptiveys_R2022b.slx` | `829e870b793acd9cc83b1605c44e8d8b24caa2d6ddd76fc88f230d2ff63b32ee` | 本轮来源 |
| `projects/bess_supervisor/models/ieee33_bess_adaptive_R2022b.slx` | `eee447e181b93f988a6ea37353e24e524a3a250769b3d526569a323d4ea33feb` | 旧模型对照 |
| `modbus_realtime.py` | `49fba9353edacf488d69c92f8b54ac89e0558f035e833cfa7d9f427a3179693c` | Python 移植及 GUI 调用 |
| `plc/easy521/FB_BESS_AdaptiveSupervisor_Easy521_body.st` | `ff30aaec211fd1cdc43b3c499176542d918f75c554e5ab5b9bac0722e72dcdab` | Easy521 REAL 版本 |
| `plc/easy521/FB_BESS_AdaptiveSupervisor_Easy521_variables.csv` | `7cd4250387eac78b96a02e4fdf26664e715b1d49bd9fea93a17d10e0ce7af21c` | Easy521 接口与初始/保持属性 |
| `plc/FB_BESS_AdaptiveSupervisor.st` | `622068ea5d1e15ba670eacbe4c4f02236aef8e94edb067e2c7cb6b529cbb3735` | 通用 LREAL 版本 |

哈希描述审查时的工作区文件，不能自动代表已经构建、部署或运行的设备版本。可机读的索引见 [`projects/bess_supervisor/model-audit.json`](../../projects/bess_supervisor/model-audit.json)。本报告不会修改此前实验结果。

下文 `C:Lx`、`S:Lx`、`B:Lx` 分别表示从以下 ZIP 成员的 `P[@Name='script']` 中按 XML 实体解码得到的文本第 x 行，**不是 XML 文件物理行号**。私有解码副本位于 `.plcidf/model_audit/<SLX SHA-256>/chart_23.m`、`chart_46.m`、`chart_58.m`；不是用户新提供的独立 `.m` 来源，也没有执行它们。

| 标记 | 新模型中完整路径 | ZIP 成员 | 脚本文本 SHA-256 |
| --- | --- | --- | --- |
| C | `Subsystem/P-Q Supervisory Controller/Supervisor Step` | `simulink/stateflow/chart_23.xml` | `71c7d4007ebbb1574605d896c7cc0370794d8edd8940e8eaac0e7de5c5e96de8` |
| S | `Subsystem/Scenario Generator/Scenario Profile` | `simulink/stateflow/chart_46.xml` | `a9ebd2a860d9cb11cc2892866c8a948477fa1f1cfb6c5e0415111237eea3fa95` |
| B | `Subsystem/BESS Equivalent Model/BESS Step` | `simulink/stateflow/chart_58.xml` | `9f646c60dcdb3d2b289cbe8c60f2bef900308894b375450054cef5d5e3b3bbf5` |

映射来源为同一包的 `simulink/stateflow/machine.xml`，不能仅根据 chart 编号猜测业务含义。三个脚本在旧模型中逐字相同，尽管对应 chart XML 的路径/编辑器元数据不同。

## 2. 完整性矩阵

“对应”表示静态逐段有对应表达式和分支，不等于 MATLAB 实际执行等价证明；状态输入为模型可达状态、输入为有限数值、参数采用本轮固定向量。

| 模型部分及来源 | Python 对照 | Easy521 ST 对照 | 结论与影响 |
| --- | --- | --- | --- |
| C:L1，7 个测量输入及 `state,p`；9 个函数返回值 | `control` 第 10–266 行，签名/返回顺序相同 | 变量 CSV 的 7 个 `r*` 输入、P/Q/mode/4 个系数/confidence 输出；20 个内部状态变量 | 控制接口完整。ST 将状态封装到 FB，不对外返回数组，并新增门控/ready 接口。 |
| C:L4–10、17，参数读取 | 第 41–73、104–107 行；`CONTROLLER_P` 第 269–305 行 | body 第 59–62、73–225 行的常量 | 35 项向量逐值匹配；`p(1)` 不在 C 中读取。 |
| C:L11–17、84，20 维状态与首次初始化 | 第 75–108、254–259 行；全零初态第 308–313 行 | body 第 8–39、52–63 行及 CSV Local 项 | 对可达初态完整对应；ST BOOL/INT 替代部分 double 状态。 |
| C:L19–40，窗口、锚点和四项在线辨识 | 第 110–153 行 | body 第 65–117 行 | 对应；不是离线拟合结果查询或训练过程。 |
| C:L43–45，系数截断及固有电压估计 | 第 156–162 行 | body 第 120–126 行 | 对应。 |
| C:L46–50，低压进入/恢复状态机 | 第 165–182 行 | body 第 127–145 行 | 严格 `<`/`>` 和 10 次恢复计数对应。 |
| C:L52–58，固有 P/Q、负载率与方向滞回 | 第 185–206 行 | body 第 148–169 行 | 对应；方向在低压模式中也更新。 |
| C:L59–73，低压无功优先、锁存后有功、正向过载补偿 | 第 209–238 行 | body 第 171–204 行 | 对应；低压优先于过载。 |
| C:L74–82，正向放电/反向充电、SOC 裕度、正常复位 | 第 240–251 行 | body 第 207–219 行 | 对应；SOC 阻断时可能保留过载方向而输出 mode=0。 |
| C:L84–85，完整状态回写及置信度平均 | 第 254–266 行 | body 第 221–226 行及 FB 内部状态 | 对应；confidence 未作为命令授权阈值。 |
| S:L1–22，4 段负载扰动及平滑边沿 | 原 GUI/control 没有该函数 | supervisor FB 没有该函数 | 这是仿真输入生成器的范围差异；不能称为控制器策略缺失，也不能把测试手写工况称为该发生器。 |
| B:L1–18，P/Q 限幅、视在功率、SOC、惯性响应 | 原 GUI/control 无此对象；`plc/tests/run_full_validation.py:401` 起有测试内的相同方程 | supervisor FB 无此对象 | 被控对象不应误作现场控制指令；测试内储能方程不是设备动态读回。 |
| `system_490.xml`，RMS/瞬时功率、标幺化、采样 | GUI 读取已经计算好的 7 个 double64 测量值，第 517–523 行 | FB 接收已处理 REAL 测量输入 | 下游移植依赖同一测点、单位、方向与快照质量；不包含原测量链。 |
| 根系统 RLC 馈线、动态负载、电源和 powergui；`system_623.xml` 的接口平滑 | 原 GUI 没有电路求解器 | supervisor FB 没有电路求解器 | 不构成完整原 SLX 仿真；专用电气库行为仍 unknown。 |
| 模型采样及 Unit Delay | GUI 第 559 行 `root.after(20, poll_loop)`，每轮 I/O 后再等待 | body 第 5 行要求 5 ms 任务，但 FB 本身不创建调度器 | 算法相同不等于墙钟时间相同；见第 6 节。 |
| ST 新增 reset/enable/input-valid | 原 C 无该接口，GUI 无统一 reset | body 第 8–49 行 | 集成扩展，非源算法遗漏。无效输入时输出置零、20 状态冻结；系数输出可能保留上一扫描值。 |

## 3. 参数、状态与数学语义

### 3.1 完整控制参数

来源为 `simulink/systems/system_518.xml`，SID 597 `Control Parameters/Value`。Python 参数赋值以 AST 读取，无需导入 GUI；与 XML 中 35 个数逐值相等。下表 p 下标从 1 开始，Python 下标减 1。

| p 下标 | 名称 | 值 | 单位/语义 |
| --- | --- | --- | --- |
| 1 | Ts | 0.005 | s，C 函数不读取；调度见第 6 节 |
| 2–4 | VON / VOFF / VREF | 0.95 / 0.975 / 0.98 | 电压 pu |
| 5–7 | LON / LOFF / LTARGET | 1 / 0.95 / 0.95 | 线路负载率比值 |
| 8–9 | PMAX / QMAX | 0.8 / 0.4 | P/Q pu，模型基值 2 MW/2 Mvar |
| 10–12 | SOCMIN / SOCMAX / SMARGIN | 0.1 / 0.9 / 0.02 | SOC 比值 |
| 13–15 | QREACH / DWELL / RECOVER | 0.95 / 10 / 10 | 比例 / 调用次数 / 调用次数 |
| 16–17 | GQ / GP | 0.75 / 0.65 | 每次调用的反馈修正增益 |
| 18–19 | sVP0 / sVQ0 | 0.12 / 0.10 | 电压 pu / 功率 pu |
| 20–23 | ALPHA / DMIN / WINDOW / DOM | 0.08 / 0.003 / 10 / 1.5 | 平滑权重 / 功率 pu / 调用次数 / 主导比 |
| 24–27 | SVPMIN / SVPMAX / SVQMIN / SVQMAX | 0.01 / 0.4 / 0.01 / 0.4 | 电压 pu / 功率 pu |
| 28 | DVMAX | 0.03 | 窗口电压变化 pu |
| 29–30 | kP0 / kQ0 | 1 / 1 | 功率 pu / 功率 pu |
| 31–35 | KALPHA / KMIN / KMAX / CINC / EPS | 0.08 / 0.2 / 1.5 / 0.05 / 0.000001 | 平滑权重 / 耦合系数边界 / 累计增量 / 数值阈值 |

通用 LREAL ST 的 `VAR CONSTANT` 同样有这 34 个使用项；Easy521 将相同值直接写在 body 中。不是把一份 Python 参数冒充 MATLAB 原参数。

### 3.2 完整 20 维状态

来源为 C:L11–14、84；模型 SID 528 `Controller State/InitialCondition` 为 20 个零，`SampleTime=0.005`。Python 全零列表相同；Easy521 CSV 初值为零/FALSE 且 `power_failure_retain=No`，不会自动承诺断电后保存辨识结果。

| MATLAB 索引 | 状态 | Easy521 变量 |
| --- | --- | --- |
| 1–5 | low, recoverCount, direction, uvCount, qLatched | xLow, iRecoverCount, iDirection, iUvCount, xQLatched |
| 6–10 | anchorV, anchorPline, anchorQline, anchorPess, anchorQess | rAnchorV, rAnchorPline, rAnchorQline, rAnchorPess, rAnchorQess |
| 11–15 | estimatorCount, sVP, sVQ, kP, kQ | iEstimatorCount, rSVP, rSVQ, rKP, rKQ |
| 16–20 | cVP, cVQ, cKP, cKQ, initialized | rCVP, rCVQ, rCKP, rCKQ, xInitialized |

首次有效执行只初始化锚点和系数，**仍会继续运行状态机并产生本次命令**，不是纯初始化空扫描；下一次调用开始增加 estimatorCount，初次辨识在首次初始化之后的第 10 次有效调用。ST reset 单独占用一次调用、清零后直接返回；下一次有效扫描与模型初次执行对应。xEnable/xInputValid 冻结不等于 reset，恢复后旧锚点仍在，是否需要重新初始化属于外部集成设计。

### 3.3 “大量试验拟合”的准确分类

1. **在线递推辨识**：每 10 次调用用当前测量减窗口锚点形成 `dV,dPL,dQL,dP,dQ`（C:L19–22）。无功主导且 `|dV|≤0.03, |dQ|≥0.003, |dQ|≥1.5|dP|` 时，计算 `sample=(dV-sVP*dP)/dQ`；样本在 `[0.01,0.4]` 时更新 `sVQ=0.92*sVQ+0.08*sample`（C:L23–25）。有功项完全对应（C:L27–29）。这是一组窗口差分比值与指数平滑，未见离线数据批量拟合、最小二乘矩阵、神经网络训练或优化器。
2. **线路耦合在线估计**：有功/无功主导时分别取 `-dPL/dP`、`-dQL/dQ`，接受 `[0.2,1.5]` 内样本，再以 0.08 权重更新 kP/kQ（C:L31–37）。这两项没有 `DVMAX` 条件，Python/ST 保留了这个区别。窗口结束后即使样本被拒绝也更新锚点、清零窗口计数（C:L39–40）。
3. **自适应反馈**：辨识值随后用于剥离储能贡献、估算固有电压与线路负载，并作为 P/Q 修正分母（C:L45、52–55、61、67、70、77、79）。因此命令依赖现场测量和在线更新的参数，而非只从试验曲线查询固定命令。无满足条件的激励时会继续使用初值或最近接受值；代码没有主动注入辨识扰动。
4. **固定调参来源 unknown**：种子 `0.12/0.10/1/1`、增益、门槛和取值边界是模型给定常量；单凭 SLX 文本无法证明它们来自解析设计、人工经验、离线试验还是拟合。未见训练脚本不等于证明开发者从未用试验调参，报告不作这种外推。
5. **confidence 是接受样本累计指标**：每次接受增加 0.05，单项截断到 1，四项取平均（C:L25、29、33、37、85）；没有残差标定、时间衰减或置信区间，也不门控命令。应显示为源码定义的辨识累计指标，不能解释为实际准确率或可安全部署概率。

### 3.4 状态机与边界的忠实语义

- 低压进入 `Vpu<0.95`；退出需 `Vpu>0.975` 且 `VnativeEstimate>0.95` 连续 10 次调用，等于门槛不算满足（C:L46–50）。
- Q 指令只在低压分支输出 `[0,0.4]`。Qcmd 与 Qess 同时达到 `0.95*0.4` 才累加 uvCount；不满足时减 1 而非直接清零，到 10 即锁存（C:L61–64）。所以该锁存不是严格的“必须连续 10 次饱和”。
- 低压有功需 qLatched 且 `SOC>0.12`；低压同时正向过载时取调压与过载减载要求中更大的有功。反向过载没有在低压分支强制充电，因为低压分支优先（C:L60–79）。这来自原策略，不是 ST 失落反向分支。
- 过载进入为 `nativeLoading>1`，退出为 `<0.95`。direction 在进入时按 Pnative 符号锁存；未退出前没有按功率反号直接换向的分支（C:L56–58）。是否增加换向逻辑需新需求，不能以移植修复为名改变源策略。
- 无低压时正向过载放电需 `SOC>0.12`，反向过载充电需 `SOC<0.88`；SOC 不满足时保持初设 P/Q/mode=0，但可能仍持有 direction（C:L59、74–80）。mode=0 并不单独证明馈线正常。
- `loading≤EPS` 或 `Sline≤EPS` 时限制/固有负载率保留 0；平方根参数以 `max(...,0)` 截断，分母系数有正下限。Python 使用 `math.hypot` 而源/ST 使用平方和开方；在正常有界输入下为相同数学式，极大值溢出、NaN/Inf 的行为未声明等价。

## 4. 场景、储能对象与电路没有混入控制器

### 4.1 原场景发生器

`system_480.xml` SID 596 的 25 项参数由 S:L1–22 使用。各段开始包含、结束不包含；边沿 `tr=0.05 s`，幅值因子为两端 `u²(3−2u)` 平滑坡道的较小值。它输出的是向动态负载接口施加的 W/var 扰动，不是测得的 V/P/Q，也不是控制器模式的直接赋值。

| 场景号 | 时间 s | BUS18 P/Q 扰动 W/var | 过载接口 P/Q 扰动 W/var |
| --- | --- | --- | --- |
| 1 | [0.2,0.8) | 800000 / 500000 | 0 / 0 |
| 2 | [1.2,1.8) | 0 / 0 | 1200000 / 100000 |
| 3 | [2.2,2.8) | 0 / 300000 | 0 / 0 |
| 4 | [3.2,3.8) | 0 / 0 | −4000000 / 0 |

Python 原 GUI 不承载该场景；既有 `plc/tests/run_full_validation.py:374` 起的六秒分段 Vnative/Pnative/Qnative 工况与本表并不相同。那是额外的简化测试输入，不能报告为逐步重放原 SLX 场景。

### 4.2 BESS 等效对象

参数来自 `system_534.xml` SID 603：`Ts=0.005, Srated=1, Pmax=0.8, Qmax=0.4, SOCmin=0.1, SOCmax=0.9, E=0.5 MWh, etaDis=etaCh=0.95, tauP=0.1 s, tauQ=0.05 s, SbaseMW=2`。SID 539 延迟初值 `[Pess,Qess,SOC]=[0,0,0.6]`，输出是延迟态，随后将 B 的 stateNext 写回。

B:L6–9 先 Q 限幅，再按视在功率剩余容量限制 P；SOC 边界阻止继续向外走。B:L10–14 对 P/Q 作 `exp(-Ts/tau)` 一阶响应，再作视在功率/SOC 截断；B:L15–17 用效率和 MWh 容量积分 SOC。它不是控制器中“用电流/功率直接认定 SOC”的算法。BMS/SOC 实际精度、PCS 响应和真实功率能力曲线仍 unknown。

当前 `sqrt(0.8²+0.4²)≈0.8944<1`，独立命令限值本身在本轮额定容量以内；但不能因此声称真实 PCS 的能力曲线/斜率/保护已实现。B:L13 的越限缩放写作 `Pnext=Pnext/smag; Qnext=Qnext/smag`，仅本模型 `Srated=1` 时等于缩放到额定圆；将来改 Srated 需审查是否乘 Srated。该边界是原模型已有表达式，在当前参数下没有发现实际差异，不作为移植 bug。

### 4.3 测量与网络范围

`system_490.xml` 将 BUS18 相 A RMS 经 `sqrt(3)/12660` 转电压 pu；BUS1 三相瞬时功率经 `1/2e6` 转 P/Q pu；线路相 A RMS 电流经 `1/110` 得 loading，再经 5 ms RateTransition 输出。Pess/Qess 经 `system_623.xml` SID 548/549 的 `-2000000` 增益转为动态负载 W/var：正 Pess 表示储能放电减少净负载，负 Pess 表示充电。现场端须证实使用同一方向约定，不能从寄存器浮点值可读推出物理方向已正确。

外围含三相电源、线路 RLC 支路、负载、动态负载接口、powergui、RMS/瞬时功率专用库；`system_623.xml` 另含 `5e-5 s` 的离散一阶接口平滑。代码中为测试而设的 `Vnative+sVP*Pess+sVQ*Qess`、`Pnative-kP*Pess` 等线性馈线关系不包括这些网络状态、RMS 时窗、库初始状态和电气求解器。

原始 ZIP 可定位上述参数和块引用，但未运行厂商库，未读取编译后 sample-time graph；库内部实现、隐含默认参数、工作区运行时注入、外部依赖的完全闭包与全电路数值轨迹一致性为 **unknown**。XML 中未见自定义初始化回调并不能排除外部 MATLAB 会话中的工作区值；不得把受控片段的解析成功升级为完整模型可执行。

## 5. 新旧 SLX 的关系

三个脚本文本、Control/Scenario/BESS 参数、控制器全零初值、BESS `[0,0,0.6]` 初值和控制采样率相同。新模型将原先根层的控制/测量/场景/BESS 及接口块包入 `Subsystem`（SID 623），通过 V1abc/I1abc/V18abc 三个输入和两个 PQ 向量输出与外部网络连接；脚本路径因此多一个 `Subsystem/` 前缀。新旧内部 MATLAB Function 的 S-Function 生成 SID 不同，不能把它误认成逻辑修改。

共同根层电气块的静态数值参数未发现改变，若干位置和显示元数据改变。powergui 引用从旧 `spspowerguiLib/powergui` / `LibraryVersion=13` 变为新 `sps_lib/powergui` / `LibraryVersion=*9`；旧包有若干 `LibrarySourceProduct_*.mxarray`，新包没有。配置中的 `StartTime=0, StopTime=4.5, FixedStep=5e-5, SolverName=ode3` 相同，部分诊断/编辑器元数据不同。**这些事实足以确认本轮审查的策略脚本没有换版，不能据此保证两套 MATLAB 库环境的全电路执行完全等价。**

## 6. Ts、调用与墙钟时间

源控制器 C 并未读取 p(1) 或实际 elapsed time；WINDOW、DWELL、RECOVER 都按调用次数计数。5 ms 的依据不仅是参数第 1 项：

- `system_490.xml` SID 505–508 RateTransition 的 `OutPortSampleTime=0.005`；
- `system_518.xml` SID 528 Controller State 和 `system_534.xml` SID 539 BESS State 的 `SampleTime=0.005`；
- `configSet0.xml` 电路 fixed step 为 0.00005 s；这是电气求解步，与 supervisor 更新周期相差 100 倍；
- Easy521 body 第 5 行要求调用程序处于 5 ms 常周期任务；本 FB 不创建/验明任务，也不证明真实设备无超期。

因此在模型预期的有效调用流中 10 次计数对应名义 50 ms；首次锚点后到第 10 次后续调用也为 50 ms。输出立即产生与计数跨越的墙钟时间要按触发相位解释，不应把“第 10 个观测样本”一概写成“距首样本精确 50 ms”。

原 GUI 实际是 `root.after(20,poll_loop)`（第 559 行）；第 462 行文档仍称 `root.after(1000,...)`。实际 GUI 每次完成同步读取、两次写入、CSV/界面工作后再延迟 20 ms，客户端 I/O timeout=2 s（第 439 行）。它既非 1 s 固定周期，也非 5 ms 固定周期；10 次调用的名义下限约 200 ms，另加工作耗时/调度抖动。把 p[0] 改成 0.005 或把 UI 延迟改 5 并不能证明闭环时序恢复一致。应先将控制步与主机 I/O/GUI 分离，明确测量新鲜度和任务调用策略；这是集成设计，不是原公式移植差错。

## 7. 差异、优先级与处理方式

P1 表示完成来源/等价性声明或现场集成前需处理，P2 表示依具体扩展需求处理；均不是已经证实的设备事故。

| 编号 | 优先级/类别 | 具体证据及影响 | 可直接处理或需另设计 |
| --- | --- | --- | --- |
| D1 | P1，调度差异 | 模型 5 ms vs GUI 第 559 行 20 ms 后再调度；第 462 行旧注释错误。相同调用轨迹不代表相同物理时间，辨识窗/恢复/锁存会变慢。 | 可直接更正文档/来源标注；实际闭环调度与主机通讯的解耦需另设计并验证，不能仅调 p(1)。 |
| D2 | P1，证据范围 | 测试六秒手写线性馈线与 S 的四场景/原电路不同（第 4 节）。 | 可直接补独立原脚本文本来源、哈希、提取/对照工具；移植 S/B 供离线重放可单独实现并清楚标识。全电路重建需另设计。 |
| D3 | P1，数值表示 | C/Python/generic 为 double/LREAL，Easy521 CSV 为 REAL；BOOL/INT 状态只在源可达状态上对应。门槛附近可能因 float32 舍入改变分支。 | 保留既有 REAL32/编译验证边界；补源脚本参与的差分与阈值检查。不能声明逐位相同或用随意宽松容差隐藏模式差异。 |
| D4 | P1，现场接口边界 | GUI 第 531 行先推进软件状态，第 544、548 行分别写 P/Q；异常可使某个写结果未知、P/Q 不成同一事务。模型没有这个异步 I/O 边界。 | 设备写入策略、确认、新鲜度、部分成功/unknown 状态需另设计；本轮无写入、无重试、不更改设备。 |
| D5 | P2，显式集成扩展 | ST body 第 8–49 行加入 reset/enable/input-valid；与 C 的活跃路径不同；冻结后恢复沿用旧锚点。 | 可直接记明接口差异；停机/故障/恢复时是否重新辨识需需求，不自动改策略。 |
| D6 | P2，原策略解释 | uvCount 失败时减 1、direction 不自动反号、SOC 阻断时 mode 可能为 0，confidence 不衰减/门控。均与源一致。 | 可直接改准确说明和对应场景覆盖；是否改变行为需提出新策略需求。没有发现可据此直接修复的移植算法 bug。 |
| D7 | P2，模型参数泛化 | B:L13 缩放只有 Srated=1 时对应额定圆，本轮 Srated 固定为 1 且稳态命令限值在圆内。 | 当前无差异；若支持改额定值或任意初态，需先明确对象规范，再改模型/测试，不能静默修正来源。 |
| D8 | unknown，外部执行环境 | 专用电气库/powergui 引用与隐藏默认值未实际加载；旧/新 powergui 引用不同。 | 保留 unknown，不安装 MATLAB、不模拟声称库已验证。外部环境验收独立进行。 |

**可以直接完善**的是来源清单、带 hash 的提取、控制块映射、参数和接口对照、离线差分、文档中的真实范围与周期表述。这些工作不需要改原 SLX 电路或控制公式。

**不能以“完善移植”自动决定**的是电气网络替代模型、真实 PCS/BMS 能力/故障约束、在线辨识激励与质量评估、超期/陈旧数据处理、通讯写入确认/失败恢复，以及是否修改方向/锁存策略。它们需要独立需求、工况和验证证据。

## 8. 本轮验证记录与未验收项

已完成：两个原始包 SHA-256；三个脚本文本按 XML 解码提取/逐字比较；machine 图表映射；35 项 XML/Python 参数 AST 数值比较；20 状态/零初态；BESS/Scenario 参数；RateTransition/UnitDelay/solver 字段；Python/ST 逐段静态公式与分支审查。原始两个 SLX 未修改。

本报告未运行 MATLAB、厂商编译、实际 PLC 任务、设备通讯或硬件闭环。现有测试文件被用于辨别验证范围，不把历史测试结果当作本轮新执行结果；测试用镜像与原 Python 互相一致，仍需来源脚本独立参与才能强化来源证据。全电路仿真轨迹、外部库默认/工作区闭包、实际部署候选哈希、设备身份、采样新鲜度、实际任务周期/超期和现场充放电符号均保持 unknown，等待各自对应的验证步骤。
