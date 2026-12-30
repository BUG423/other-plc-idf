# 联合电压/负载 P/Q 控制候选

本例实现[联合优化设计](../../../docs/architecture/BESS_JOINT_PQ_DESIGN_2026-12-03.md)的纯计算部分：同一目标同时考虑电压带越界、线路负载超限、出力和动作变化。正常优化保留P±0.8、Q0～0.4、SOC方向、变化率、信赖域和额定容量约束；独立SOC保护可以显式覆盖普通变化率/信赖域，避免无解时旧放电继续保持。

这是**离线候选，尚未接入已运行的NET2应用**。ST示例MAIN默认未使能；没有Modbus、D地址、自动写回或烧录行为。ARM算法对象不等于完整Easy521应用。

## Python参考和PLC接口

Python实现：[joint_control.py](../../../src/plc_idf/bess/joint_control.py)。只依赖Python标准库，求解不修改确认指令历史。

```python
from plc_idf.bess.joint_control import JointMeasurement, solve_joint_pq

sample = JointMeasurement(
    v=0.8870623427, p_line=1.9578836876, q_line=0.2789434264,
    loading=1.6398096406, soc=0.6, p_feedback=0.0, q_feedback=0.0,
    p_previous=0.0, q_previous=0.0, dt_s=0.2,
    feedback_source="estimated", input_valid=True,
)
result = solve_joint_pq(sample)
print(result)  # 计算及显示，不连接设备、不发送指令。

from plc_idf.bess.joint_safety import apply_joint_safety

# 此处为纯离线例子；现场必须使用真实在途/未知/部分写状态。
decision = apply_joint_safety(sample, result, write_unresolved=False)
print(decision)  # 仍为待确认候选，不表示已经施加。
```

默认首步约P=0.16、Q=0.08；这仅是有界候选。必须同时看predicted_v/predicted_loading、两项violation和feedback_source，不能把status=OK说成电压/负载已达标或设备已接受。

PLC使用 [main.st](main.st) 的 `FB_BESS_JOINT_PQ`。主要输入：

| 输入 | 合同 |
| --- | --- |
| xExecute / xInputValid | 新合格测量的计算请求及有效标志；均由调用者提供，不是函数自己读取源时钟 |
| rVpu、rPline、rQline、rLoading | 对齐的当前四项电网测量 |
| rSOC、rPess、rQess | 实测或明确标记的估计，不能将新指令直接作为已实现反馈 |
| rPrevP、rPrevQ | 最近分别确认的设定，不是前一次求解结果 |
| rDtS | 两次更新的真实/明确标记仿真时间，秒 |
| xEstimatedFeedback | 输出继续保留该来源标记 |
| 其余系数/权重/边界 | 与Python JointControlConfig对应；默认值见源码及设计报告 |

输出 `xValid=TRUE、iStatus=0` 才表示有可讨论的数值候选；1为未执行、2输入错误、3硬域不可行、4数值失败。失败时的数值0只是占位，不是应发送的零命令。真实写入未知或部分确认不能通过再次调用求解器清除。

### 独立保护监督

Python为 [joint_safety.py](../../../src/plc_idf/bess/joint_safety.py)，PLC为 [safety.st](safety.st) 的 `FB_BESS_JOINT_SAFETY`。它接收可信SOC、安全快照、最近ACK、求解候选及写未决标志。

- 正常情况透传合法候选。
- SOC禁止当前充放电方向但旧ACK仍沿该方向时，即使QP无解，也明确提出P=0、保持合法Q的保护候选。
- 保护标记rate/trust override及requires_ack，不假装满足普通QP的全部约束。
- 未知、在途或部分写入时不产生新候选；无效SOC/ACK也不猜测保护值。

保护FB状态与QP FB不同：0=PASS_THROUGH、2=NO_VALID_COMMAND、3=SOC_PROTECTIVE_P_ZERO。必须检查当前调用的xValid、xRateTrustOverride、xRequiresAck和读代，不能混用两个FB的iStatus解释。保护设定得到ACK之前，旧出力仍可能生效；得到ACK之后，实际出力仍有惯性。估计SOC不能代替真实BMS。

## 本地复现

在仓库根目录使用已有环境；不安装MATLAB或外部优化库：

```bash
.venv/bin/python -m pytest -o addopts='' -q tools/tests/test_bess_joint_control.py tools/tests/test_bess_joint_control_st.py tools/tests/test_bess_joint_safety.py tools/tests/test_bess_joint_safety_st.py tools/tests/test_compare_bess_joint_control.py
```

ST测试调用现有MatIEC真正生成C，在主机运行FB，并检查ARM freestanding对象；需要已有固定MatIEC与LLVM。测试不会安装工具链或访问PLC。

完整闭环基准使用[比较脚本](../../../tools/compare_bess_joint_control.py)，参数和各配置复现命令见[基准报告](../../../docs/reports/BESS_JOINT_CONTROL_BENCHMARK_2026-12-03.md)。该脚本使用明确标识的馈线代理和储能动态，不是完整SLX电路或真实反馈。

## 接入边界

现有NET2控制应用仍运行旧策略。将本FB接入现场，还需完成：合格测量的读代绑定、可靠dt、真实反馈/估计质量、分通道确认状态、硬不可行/保护流程，以及完整应用重新构建与真机验收。

不能把本ST文件传给原native构建器就声称完成策略替换：原适配器期待旧Mailbox接口，新FB并不提供该完整应用接口。TASK的200ms只是示例配置，也不自动改变既有原生载体的实际任务周期。

如果硬域为空，solver不产生新指令；独立监督层仅在可信的SOC方向条件下产生显式撤旧候选，其他无解仍需上层报警/设备保护约定。不能将“不发送”“已提出P0”或“P0已ACK”直接说成物理已经停止。融合优化与安全监督各自承担不同责任。
